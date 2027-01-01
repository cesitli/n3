"""Site kapaliyken bildirim (142): haberler (app/news.py) kisinin izin verdigi telefona ya da bilgisayara da duser.

Tarayicinin bildirim servisi (Google, Apple, Mozilla, Microsoft) yalniz "bak" diye durtulur: icinde yazi, ad, is ya da hesap yoktur.
Yaziyi cihazin kendisi siteden, kendi oturumuyla alir (/sw.js, /v1/bildirim/yeni). Anahtar N3_HMAC_KEY'den turetilir, ayrica
bir sey ayarlanmaz. Gece yalniz karsi tarafin yaptigi ve cok yaklasan randevu duser; oburleri sabahi bekler.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from datetime import datetime
from functools import lru_cache
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import news
from app.agent.flow import FlowError
from app.config import get_settings
from app.db.pool import anon_tx, owner_tx

log = logging.getLogger("n3.push")

# Bildirim adresini tarayici verir; sunucu yalniz bilinen servislere istek atar.
HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "push.services.mozilla.com", "push.apple.com", "notify.windows.com")
EVERY_S = 30
TTL_S = 12 * 3600            # cihaz kapaliysa servis bu kadar saklar
NIGHT = (23, 8)
CLOSED = "Bildirim henüz kurulmadı."


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


@lru_cache(maxsize=2)
def _key(secret: str):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    order = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551      # P-256
    n = int.from_bytes(HKDF(algorithm=SHA256(), length=48, salt=None, info=b"n3/push/v1").derive(secret.encode()), "big")
    return ec.derive_private_key(n % (order - 1) + 1, ec.SECP256R1())


def ready() -> bool:
    return len(get_settings().hmac_key) >= 32


def public_key() -> str:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    return _b64(_key(get_settings().hmac_key).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))


def _token(endpoint: str) -> str:
    """Istegin bu siteden geldigini gosteren imza (VAPID). Iletisim alaninda yalniz sitenin adresi vardir."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.hashes import SHA256

    u = urlsplit(endpoint)
    body = ".".join(_b64(json.dumps(x, separators=(",", ":")).encode()) for x in (
        {"typ": "JWT", "alg": "ES256"}, {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": get_settings().public_base_url.rstrip("/")}))
    r, s = decode_dss_signature(_key(get_settings().hmac_key).sign(body.encode(), ec.ECDSA(SHA256())))
    return f"{body}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def allowed(endpoint: str) -> bool:
    try:
        u = urlsplit(endpoint)
        port = u.port
    except ValueError:
        return False
    h = (u.hostname or "").lower()
    return u.scheme == "https" and port in (None, 443) and not u.username and len(endpoint) <= 1000 and any(h == x or h.endswith("." + x) for x in HOSTS)


# ---------------------------------------------------------------------------
# Kisinin actigi ve kapattigi cihaz
# ---------------------------------------------------------------------------
def _told(rows: list[dict]) -> dict[str, str]:
    return {r["key"]: r["stamp"] for r in rows}


async def state(conn: AsyncConnection) -> dict:
    """Bildirim acilabiliyor mu; acilacaksa sitenin herkese acik anahtari."""
    cur = await conn.execute("SELECT to_regclass('core.push_subs') IS NOT NULL AS ok")
    return {"key": public_key()} if (await cur.fetchone())["ok"] and ready() else {"key": None}


async def open_(conn: AsyncConnection, me: UUID, endpoint: str) -> None:
    if not allowed(endpoint):
        raise FlowError("Bu tarayıcının bildirim servisini tanımıyorum.", 422)
    if not ready():
        raise FlowError(CLOSED, 503)
    rows = await news.collect(conn, me)
    try:
        await conn.execute("SELECT core.push_open(%s, %s)", (endpoint, Jsonb(_told(rows))))
    except errors.UndefinedFunction as e:
        raise FlowError(CLOSED, 503) from e


async def close(conn: AsyncConnection, endpoint: str) -> None:
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.push_close(%s)", (endpoint,))
    except errors.UndefinedFunction:
        return


async def fresh(conn: AsyncConnection, me: UUID, endpoint: str) -> list[dict]:
    """Durtulen cihazin gosterecegi haberler: yalniz kendi hesabinin, hala gecerli olanlar."""
    try:
        async with conn.transaction():
            r = await (await conn.execute("SELECT fresh FROM core.push_subs WHERE endpoint = %s AND owner_id = %s", (endpoint, me))).fetchone()
    except errors.UndefinedTable:
        return []
    return [x for x in news.face(await news.collect(conn, me)) if x["key"] in r["fresh"]] if r else []


# ---------------------------------------------------------------------------
# Durtme
# ---------------------------------------------------------------------------
def worth(rows: list[dict], told: dict[str, str], now: datetime | None = None) -> list[dict]:
    """Bu cihaza henuz soylenmemis haberler. Gece yalniz bekletilemeyenler."""
    h = (now or datetime.now(news.TZ)).hour
    night = h >= NIGHT[0] or h < NIGHT[1]
    return [r for r in rows if told.get(r["key"]) != r["stamp"] and not (night and r.get("calm"))]


async def _send(client: httpx.AsyncClient, endpoint: str) -> str:
    try:
        r = await client.post(endpoint, headers={"TTL": str(TTL_S), "Urgency": "normal", "Content-Length": "0",
                                                 "Authorization": f"vapid t={_token(endpoint)}, k={public_key()}"})
    except httpx.HTTPError as e:
        log.warning("bildirim gonderilemedi (%s)", e.__class__.__name__)
        return "failed"
    if r.status_code in (404, 410):       # izin geri alindi ya da cihaz degisti
        return "gone"
    if r.status_code >= 300:
        log.warning("bildirim servisi %s: %s", urlsplit(endpoint).hostname, r.status_code)
        return "failed"
    return "sent"


async def _one(client: httpx.AsyncClient, gate: asyncio.Semaphore, sub: dict) -> bool:
    async with gate:
        async with owner_tx(sub["owner_id"]) as conn:
            rows = await news.collect(conn, sub["owner_id"])
        new = worth(rows, sub["told"])
        # soylenenler: hala duran eskiler ve simdi soylenenler; gecen haberin anahtari birikmez
        told = {k: v for k, v in sub["told"].items() if any(r["key"] == k for r in rows)} | _told(new)
        st = await _send(client, sub["endpoint"]) if new else "quiet"
        async with anon_tx() as conn:
            await conn.execute("SELECT core.push_result(%s, %s, %s, %s)", (sub["id"], st, Jsonb(told), [r["key"] for r in new]))
    return st == "sent"


async def sweep(client: httpx.AsyncClient | None = None, limit: int = 200) -> int:
    """Yeni haberi olan cihazlari durter. Birden cok isci ayni cihazi almaz (push_due). Donus: giden sayisi."""
    if not ready():
        return 0
    try:
        async with anon_tx() as conn:
            subs = list(await (await conn.execute("SELECT * FROM core.push_due(%s, %s)", (list(news.book()["events"]), limit))).fetchall())
    except errors.UndefinedFunction:      # 142 kurulmadi
        return 0
    if not subs:
        return 0
    gate = asyncio.Semaphore(4)           # havuzu siteye birakir
    own = client or httpx.AsyncClient(timeout=10)
    try:
        done = await asyncio.gather(*(_one(own, gate, s) for s in subs), return_exceptions=True)
    finally:
        if client is None:
            await own.aclose()
    for e in done:
        if isinstance(e, Exception):
            log.error("bildirim hazirlanamadi: %s", e.__class__.__name__, exc_info=e)
    return sum(1 for x in done if x is True)


async def loop() -> None:
    while True:
        await asyncio.sleep(EVERY_S)
        try:
            await sweep()
        except Exception:      # veritabani yoksa bir sonraki turda
            log.exception("bildirimler gonderilemedi")
