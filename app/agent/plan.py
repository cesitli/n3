"""Plan akisi (032, 033): katilimcilara katilim / oylama baglantisi ve sonucu kesinlestirme.

Akis islem sozlugundendir (flow 'plan'); burada yalniz cekirdegin uc isi var:
- Ozet onaylaninca baglanti: token, sunucunun gizli anahtariyla (HMAC) is kimligi + rastgele tuzdan turetilir;
  kayitta yalniz tuz ve token ozeti durur (veritabanindan baglanti uretilemez). Isin sahibi sayfayi yeniden
  acinca ayni baglanti ayni anahtarla yeniden hesaplanir. Gondermeyi kullanici yapar (WhatsApp'i kendisi acar);
  platform kimseye mesaj atmaz.
- Baglantiyi acan oturumsuz kisi katilir / katilamaz der, secenek varsa birini oylar (core.plan_poll_vote).
- Sonucu yalniz isin sahibi kesinlestirir: is islemin ilk sonucuyla (sozlukte, or. 'Plan yapıldı') kapanir.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app import actions
from app.agent.flow import FlowError, load_intent
from app.config import get_settings

PHASE = "gathering"           # baglanti gonderildi, yanitlar bekleniyor
_SKIP = {None, "", "Geçildi", "Bilmiyorum"}


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _token(intent_id: UUID, salt: str) -> str | None:
    """Baglanti tokeni: HMAC(gizli anahtar, is + tuz). Anahtar yoksa (gelistirme) baglanti yeniden gosterilemez."""
    key = get_settings().hmac_key
    if not key:
        return None
    mac = hmac.new(key.encode(), f"poll:{intent_id}:{salt}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")[:32]


def poll_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/oy/{token}"


def lines_of(constraints: dict) -> list[str]:
    """Plan ozeti: kullanicinin cevaplari ("Kimlerle: İş arkadaşları"). Metni kullanici gorur ve kendisi paylasir."""
    ans = constraints.get("answers", [])
    rest = [a for a in ans if not a.get("decides")] or ans   # yolu belirleyen cevap baslikta zaten var
    return [f"{str(a['label']).rstrip('?').strip()}: {a['value']}"[:200] for a in rest
            if a.get("value") not in _SKIP][:8]


def options_of(constraints: dict) -> list[str]:
    """Oylanacak secenekler: birden cok secilen cevap (multi_select; or. Mekan: Restoran, Kafe, Ev)."""
    for a in constraints.get("answers", []):
        raw, value = a.get("raw"), str(a.get("value") or "")
        if a.get("type") == "multi_select" and isinstance(raw, list) and len(raw) >= 2:
            parts = [p.strip() for p in value.split(", ")]
            if len(parts) == len(raw) and all(1 <= len(p) <= 60 for p in parts):
                return parts[:8]
    return []


def share_text(title: str, lines: list[str], url: str | None) -> str:
    body = "\n".join([title, *lines])
    tail = f"\nGeliyor musun? Buradan yanıtla: {url}" if url else ""
    return (body + tail)[:900]


async def start(conn: AsyncConnection, owner_id: UUID, intent: dict, constraints: dict, title: str) -> dict:
    """Ozet onaylandi: baglanti kurulur ve is 'yanit bekleniyor' asamasina gecer. Ozel nitelikli iste baglanti
    kurulmaz (yalniz ozet; kullanici kendisi paylasir)."""
    lines = lines_of(constraints)
    url = None
    if not constraints.get("sensitive_flag"):
        salt = secrets.token_urlsafe(12)
        token = _token(intent["id"], salt) or secrets.token_urlsafe(24)
        constraints["poll"] = {"h": token_hash(token).hex(), "s": salt, "title": title[:120], "lines": lines,
                               "options": options_of(constraints),
                               "at": datetime.now(timezone.utc).isoformat()}
        url = poll_url(token)
    constraints.pop("current_card_id", None)
    await conn.execute(
        "UPDATE core.intents SET phase = %s, state = 'awaiting_external', constraints = %s WHERE id = %s",
        (PHASE, Jsonb(constraints), intent["id"]))
    await _event(conn, owner_id, intent["id"], "plan_poll_created", {"options": len((constraints.get("poll") or {}).get("options") or []),
                                                                      "link": url is not None})
    return _share(title, lines, url, (constraints.get("poll") or {}).get("options") or [])


def _share(title: str, lines: list[str], url: str | None, options: list[str]) -> dict:
    text = share_text(title, lines, url)
    return {"title": title, "lines": lines, "options": options, "url": url, "share_text": text,
            "wa": "https://wa.me/?text=" + quote(text)}


def link_of(intent_id: UUID, constraints: dict) -> str | None:
    """Isin sahibi icin mevcut baglanti (yeniden hesaplanir; ozet tutmuyorsa yok)."""
    p = constraints.get("poll") or {}
    tok = _token(intent_id, p["s"]) if p.get("s") else None
    return poll_url(tok) if tok and token_hash(tok).hex() == p.get("h") else None


async def view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Isin sahibi: paylasim metni (baglantiyla), secenekler ve gelen yanitlar."""
    intent = await load_intent(conn, intent_id)
    c = intent["constraints"] or {}
    if not actions.is_plan(c.get("route") or intent["kind"]) or intent["phase"] != PHASE:
        raise FlowError("Bu iş için katılım bağlantısı yok.", 409)
    p = c.get("poll") or {}
    from app.agent.jobs import job_title

    title = p.get("title") or job_title(c, intent["goal_summary"])
    return {**_share(title, p.get("lines") or lines_of(c), link_of(intent_id, c), p.get("options") or []),
            "linked": bool(p), "tally": await tally(conn, owner_id, intent_id)}


async def relink(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Yeni baglanti (eskisi gecersiz olur): kullanici ilk baglantiyi kaybettiyse."""
    intent = await load_intent(conn, intent_id)
    c = dict(intent["constraints"] or {})
    if intent["phase"] != PHASE or not actions.is_plan(c.get("route") or intent["kind"]):
        raise FlowError("Bu iş için katılım bağlantısı yok.", 409)
    from app.agent.jobs import job_title

    return await start(conn, owner_id, intent, c, job_title(c, intent["goal_summary"]))


async def tally(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Isin sahibi icin: oy sayilari ve kim ne dedi (ad yalniz sahibine gorunur)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.plan_poll_tally(%s) AS t", (intent_id,))
            t = (await cur.fetchone())["t"] or {}
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return {"yes": 0, "no": 0, "options": {}, "people": []}
    cur = await conn.execute(
        """SELECT DISTINCT ON (payload ->> 'voter') payload, created_at FROM core.events
            WHERE owner_id = %s AND intent_id = %s AND kind = 'plan_vote'
            ORDER BY payload ->> 'voter', created_at DESC""", (owner_id, intent_id))
    people = sorted(({"name": r["payload"].get("name") or "İsimsiz", "attend": bool(r["payload"].get("attend")),
                      "option": r["payload"].get("option"), "at": r["created_at"].isoformat()}
                     for r in await cur.fetchall()), key=lambda x: x["at"])
    return {"yes": int(t.get("yes") or 0), "no": int(t.get("no") or 0), "options": t.get("options") or {},
            "people": people[-50:]}


class FinalIn(BaseModel):
    option: str | None = Field(default=None, max_length=60)


async def finalize(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: FinalIn) -> dict:
    """Sonucu kesinlestir: is islemin ilk sonucuyla kapanir; secilen secenek (varsa) olay kaydina yazilir."""
    from app.agent import outcomes
    from app.agent.jobs import job_title

    intent = await load_intent(conn, intent_id)
    c = dict(intent["constraints"] or {})
    route = c.get("route") or intent["kind"]
    if not actions.is_plan(route) or intent["phase"] != PHASE:
        raise FlowError("Bu iş kesinleştirilecek bir plan değil.", 409)
    opts = (c.get("poll") or {}).get("options") or []
    if body.option is not None and body.option not in opts:
        raise FlowError("Bu seçenek planda yok.", 422)
    t = await tally(conn, owner_id, intent_id)
    await _event(conn, owner_id, intent_id, "plan_finalized", {"option": body.option, "yes": t["yes"], "no": t["no"]})
    key = actions.close_outcome(route)
    if key and await outcomes.available(conn):
        try:
            result = await outcomes.close_intent(conn, owner_id, intent_id, key)
        except outcomes.OutcomeError as e:
            raise FlowError(str(e), e.status) from e
    else:
        await conn.execute("UPDATE core.intents SET phase = 'done', state = 'closed' WHERE id = %s", (intent_id,))
        result = {"outcome": key, "label": "Plan yapıldı"}
    title = job_title(c, intent["goal_summary"])
    lines = lines_of(c) + ([f"Seçilen: {body.option}"] if body.option else []) + \
        ([f"Katılan: {t['yes']} kişi"] if t["yes"] else [])
    text = "\n".join([title + " · kesinleşti", *lines])[:900]
    return {**(result or {}), "plan": {"title": title, "lines": lines, "share_text": text,
                                       "wa": "https://wa.me/?text=" + quote(text)}}


async def _event(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, kind: str, payload: dict) -> None:
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','app','inbound',%s,%s)""", (owner_id, intent_id, kind, Jsonb(payload)))


# ---------------------------------------------------------------------------
# Katilimci (oturumsuz)
# ---------------------------------------------------------------------------
class VoteIn(BaseModel):
    voter: str = Field(pattern=r"^[A-Za-z0-9_-]{8,40}$")
    name: str | None = Field(default=None, max_length=40)
    attend: bool
    option: str | None = Field(default=None, max_length=60)


_GONE = "Bağlantı bulunamadı ya da süresi geçti."


async def peek(conn: AsyncConnection, token: str) -> dict:
    if not 20 <= len(token) <= 64:
        raise FlowError(_GONE, 404)
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.plan_poll_peek(%s)", (token_hash(token),))
            r = await cur.fetchone()
    except errors.UndefinedFunction as e:
        raise FlowError("Katılım bağlantıları henüz açılmadı.", 503) from e
    if not r:
        raise FlowError(_GONE, 404)
    t = r["tally"] or {}
    return {"title": r["title"], "lines": r["lines"], "options": r["options"], "open": r["open"],
            "tally": {"yes": int(t.get("yes") or 0), "no": int(t.get("no") or 0), "options": t.get("options") or {}}}


async def vote(conn: AsyncConnection, token: str, body: VoteIn) -> dict:
    if not 20 <= len(token) <= 64:
        raise FlowError(_GONE, 404)
    name = " ".join((body.name or "").split()) or None
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.plan_poll_vote(%s, %s, %s, %s, %s) AS t",
                                     (token_hash(token), body.voter, name, body.attend,
                                      body.option if body.attend else None))
            t = (await cur.fetchone())["t"] or {}
    except errors.UndefinedFunction as e:
        raise FlowError("Katılım bağlantıları henüz açılmadı.", 503) from e
    except errors.NoDataFound as e:
        raise FlowError(_GONE, 404) from e
    except errors.ObjectNotInPrerequisiteState as e:
        raise FlowError("Plan kesinleşti; yanıt artık değişmiyor.", 409) from e
    except errors.InvalidParameterValue as e:
        raise FlowError("Yanıt geçersiz.", 422) from e
    except errors.ProgramLimitExceeded as e:
        raise FlowError("Bu plana çok fazla yanıt geldi.", 429) from e
    return {"ok": True, "tally": {"yes": int(t.get("yes") or 0), "no": int(t.get("no") or 0),
                                  "options": t.get("options") or {}}}
