"""Kaynak takibi (056, Anayasa 17.8-17.9): kisi nereden geldi, kampanya kodu, izin.

Kural:
  - Reklam ya da kampanya linkiyle gelen (adreste n3c / utm_* / tiklama kimligi / k=p olan) her inis kisisel
    veri olmadan gunluk sayaca bir ekler (core.touch_count). Cihaza bir sey yazilmaz.
  - Kaynak cerezleri yalniz ziyaretci izin seridinde "Kabul et" derse yazilir (KVKK cerez rehberi: reklamla
    ilgili amaclar acik riza ister). Reddederse yalniz bu tercih hatirlanir (n3_rz=0), baska bir sey saklanmaz.
  - Iki cerez, ikisi de httpOnly + imzali (HMAC): n3_ft ilk dokunus (kayit hunisi), n3_lt son dokunus (islemler).
    Icerikte kisiyi tanitan bir sey yok: kampanya kodu, utm degerleri, tiklama kimliginin TURU, gelen site, an.
  - Cekirdek dokunusu dogrudan kullanmaz; kampanyayi veritabanindan yeniden denetler (core.touch_resolve).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import time
from urllib.parse import parse_qsl, urlsplit

from fastapi import Request, Response

from app.config import get_settings

log = logging.getLogger("n3.attribution")

FIRST, LAST, CONSENT = "n3_ft", "n3_lt", "n3_rz"
TOUCH_DAYS = 30
CONSENT_DAYS = 180

_UTM = {"utm_source": "s", "utm_medium": "m", "utm_campaign": "n", "utm_content": "t"}
_CLICK = {"gclid": "g", "gbraid": "g", "wbraid": "g", "fbclid": "f", "ttclid": "t"}
_CODE = re.compile(r"^[a-z0-9]{6,16}$")
_CLEAN = re.compile(r"[^a-z0-9._-]")
_REF = (("instagram.com", "instagram"), ("facebook.com", "facebook"), ("fb.com", "facebook"),
        ("youtube.com", "youtube"), ("youtu.be", "youtube"), ("tiktok.com", "tiktok"))


def _clean(v: str) -> str | None:
    v = _CLEAN.sub("", v.lower())[:40]
    return v or None


def referrer_label(referer: str | None, own_host: str | None = None) -> str | None:
    """Gelen sitenin yalniz tanidik adi (tam adres saklanmaz)."""
    if not referer:
        return None
    try:
        host = (urlsplit(referer).hostname or "").lower()
    except ValueError:
        return None
    if not host or (own_host and host == own_host.lower()):
        return None
    for part, label in _REF:
        if host == part or host.endswith("." + part):
            return label
    if host.startswith("google.") or ".google." in host:   # google.com, www.google.com.tr
        return "google"
    return "other"


def touch_from(query: str, referer: str | None = None, own_host: str | None = None,
               now: float | None = None) -> dict | None:
    """Adres sorgusundan dokunus. Ilgili parametre yoksa None (siradan bir sayfa acilisi dokunus degildir)."""
    q = {k.lower(): v for k, v in parse_qsl((query or "")[:2000], keep_blank_values=False)}
    t: dict = {}
    code = (q.get("n3c") or "").lower()
    if _CODE.match(code):
        t["c"] = code
    if q.get("k") == "p":
        t["k"] = "p"
    for name, key in _UTM.items():
        if name in q and (v := _clean(q[name])):
            t[key] = v
    for name, kind in _CLICK.items():
        if q.get(name):
            t["x"] = kind      # yalniz tur; kimligin degeri saklanmaz
            break
    if not t:
        return None
    if ref := referrer_label(referer, own_host):
        t["r"] = ref
    t["a"] = int(now if now is not None else time.time())
    return t


def _key() -> bytes | None:
    k = get_settings().hmac_key
    return hashlib.sha256(b"n3-touch|" + k.encode()).digest() if k else None


def sign(touch: dict) -> str | None:
    key = _key()
    if key is None:
        return None
    body = base64.urlsafe_b64encode(json.dumps(touch, separators=(",", ":")).encode()).rstrip(b"=")
    mac = base64.urlsafe_b64encode(hmac.new(key, body, hashlib.sha256).digest()[:16]).rstrip(b"=")
    return (body + b"." + mac).decode()


def verify(raw: str | None, max_age_days: int = TOUCH_DAYS, now: float | None = None) -> dict | None:
    key = _key()
    if not raw or key is None or len(raw) > 1200 or "." not in raw:
        return None
    body, mac = raw.rsplit(".", 1)
    want = base64.urlsafe_b64encode(hmac.new(key, body.encode(), hashlib.sha256).digest()[:16]).rstrip(b"=").decode()
    if not hmac.compare_digest(want, mac):
        return None
    try:
        t = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(t, dict) or not isinstance(t.get("a"), int):
        return None
    if (now if now is not None else time.time()) - t["a"] > max_age_days * 86400:
        return None
    return t


def consented(request: Request) -> bool:
    return request.cookies.get(CONSENT) == "1"


def read(request: Request, which: str = LAST) -> str | None:
    """Cekirdege verilecek dokunus (JSON metni); izin yoksa ya da imza tutmuyorsa None."""
    if not consented(request):
        return None
    t = verify(request.cookies.get(which))
    return json.dumps(t, separators=(",", ":")) if t else None


def write(response: Response, touch: dict, first_exists: bool) -> None:
    s = get_settings()
    v = sign(touch)
    if v is None:
        return
    opts = {"httponly": True, "secure": s.cookie_secure, "samesite": "lax", "path": "/", "max_age": TOUCH_DAYS * 86400}
    response.set_cookie(LAST, v, **opts)
    if not first_exists:
        response.set_cookie(FIRST, v, **opts)


def set_consent(response: Response, accept: bool) -> None:
    s = get_settings()
    # Tercih cerezi JS'e acik: serit bir daha cikmasin diye arayuz okur. Kisisel veri icermez.
    response.set_cookie(CONSENT, "1" if accept else "0", httponly=False, secure=s.cookie_secure, samesite="lax",
                        path="/", max_age=CONSENT_DAYS * 86400)
    if not accept:
        response.delete_cookie(FIRST, path="/")
        response.delete_cookie(LAST, path="/")


def own_host() -> str | None:
    return urlsplit(get_settings().public_base_url).hostname


async def count_landing(touch: dict) -> None:
    """Anonim gunluk sayac; hata sayfanin acilmasini engellemez."""
    from app.db.pool import anon_tx

    try:
        async with anon_tx() as conn:
            await conn.execute("SELECT core.touch_count(%s::jsonb)", (json.dumps(touch),))
    except Exception:  # noqa: BLE001  sayac olcumdur; sayfa her durumda acilir
        log.warning("inis sayaci yazilamadi", exc_info=True)


async def note(owner_id, stage: str, request: Request) -> None:
    """Kazanim adimi ('guest' | 'registered'); ilk dokunus izin varsa cerezden. Hata akisi durdurmaz."""
    from app.db.pool import owner_tx, set_touch

    set_touch(read(request, FIRST))
    try:
        async with owner_tx(owner_id) as conn:
            await conn.execute("SELECT core.acquisition_note(%s)", (stage,))
    except Exception:  # noqa: BLE001  olcumdur; kayit ve oturum akisi her durumda surer
        log.warning("kazanim yazilamadi", exc_info=True)
    finally:
        set_touch(read(request, LAST))


class LandingMiddleware:
    """Sayfa (HTML) acilislarinda kampanya parametrelerini sayar; izin onceden verildiyse kaynak cerezlerini
    yeniler. API ve statik dosya isteklerine dokunmaz."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET" or not scope.get("query_string"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path.startswith(("/v1/", "/static/", "/a2a")) or "." in path.rsplit("/", 1)[-1]:
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        touch = touch_from(scope["query_string"].decode("latin-1"), headers.get("referer"), own_host())
        if touch is None:
            return await self.app(scope, receive, send)
        cookies = _cookies(headers.get("cookie", ""))
        extra = []
        if cookies.get(CONSENT) == "1" and (v := sign(touch)) is not None:
            s = get_settings()
            attrs = f"Path=/; Max-Age={TOUCH_DAYS * 86400}; HttpOnly; SameSite=Lax" + ("; Secure" if s.cookie_secure else "")
            extra.append((b"set-cookie", f"{LAST}={v}; {attrs}".encode()))
            if not verify(cookies.get(FIRST)):
                extra.append((b"set-cookie", f"{FIRST}={v}; {attrs}".encode()))

        async def send2(message):
            # Yalniz acilan sayfa sayilir: eski adresten okunur adrese yonlendirme (301) ikinci kez sayilmaz,
            # bulunamayan sayfa hic sayilmaz. Cerez de yalniz o zaman yazilir.
            if message["type"] == "http.response.start" and message.get("status") == 200:
                await count_landing(touch)
                if extra:
                    message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        return await self.app(scope, receive, send2)


def _cookies(raw: str) -> dict:
    out = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out
