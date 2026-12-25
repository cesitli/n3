"""Isletme sayfalarinin ajanlara acik yuzu (plan adimi J; A2A, JSON-RPC 2.0, protokol 0.3).

Her yayindaki isletme sayfasinin bir ajan karti vardir: /a2a/is/<id>/.well-known/agent-card.json. Karttaki
yetenekler (skills) sayfada acik modullerin yuzlerinden (Module.faces) uretilir; sabit liste yoktur.

Kurallar (Anayasa: model onerir, cekirdek karar verir; dis icerik veridir):
- Dis ajan yalniz yapilandirilmis veri gonderir (message.parts icinde kind="data": {"skill", "input"}).
  Metin parcasi islenmez; dis ajanin metni hicbir zaman modele gitmez. Model bu yolda hic cagrilmaz.
- read yuzleri sayfada herkese acik olan bilgiyi doner (kimlik ve iletisim yok).
- request yuzleri baglayici isi YAPMAZ: girdi cekirdekte denetlenir (hizmet var mi, saat bos mu, adet var mi)
  ve insanin acip kendisinin gonderecegi sayfa baglantisi doner. Son karar insanda; otomatik kabul yok.
- Yalniz baglantiyla acilan (ozel nitelikli rol) sayfalarin karti yoktur.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from typing import Annotated, Any, Literal
from uuid import UUID

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import modules
from app.agent.flow import FlowError
from app.config import get_settings

PROTOCOL = "0.3.0"
SITE = "Çeşitli İlanlar"

# JSON-RPC hata kodlari (A2A)
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
CONTENT_TYPE_NOT_SUPPORTED = -32005
NOT_FOUND = -32001        # sayfa yok ya da ajanlara kapali
INTERNAL = -32603


def base() -> str:
    return get_settings().public_base_url.rstrip("/")


def agent_url(listing_id: UUID | str) -> str:
    return f"{base()}/a2a/is/{listing_id}"


def card_url(listing_id: UUID | str) -> str:
    return f"{agent_url(listing_id)}/.well-known/agent-card.json"


# ---------------------------------------------------------------------------
# Girdiler (dis veri: siki sema, fazla alan yok)
# ---------------------------------------------------------------------------
_Name = Annotated[str, Field(min_length=1, max_length=120)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoInput(_In):
    pass


class AvailabilityIn(_In):
    services: Annotated[list[_Name], Field(min_length=1, max_length=5)]
    date: dt.date | None = None
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None


class BookingRequestIn(AvailabilityIn):
    date: dt.date
    time: Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class RentalDaysIn(_In):
    item: Annotated[str, Field(min_length=1, max_length=40)]


class RentalRequestIn(RentalDaysIn):
    date_from: dt.date
    date_to: dt.date


class OrderLine(_In):
    name: _Name
    qty: Annotated[int, Field(ge=1, le=999)]


class OrderRequestIn(_In):
    items: Annotated[list[OrderLine], Field(min_length=1, max_length=20)]
    delivery: Literal["pickup", "delivery", "cargo"] | None = None


INPUTS: dict[str, type[_In]] = {
    "page.profile": NoInput, "reviews.list": NoInput, "order.availability": NoInput,
    "booking.availability": AvailabilityIn, "booking.request": BookingRequestIn,
    "rental.days": RentalDaysIn, "rental.request": RentalRequestIn,
    "order.request": OrderRequestIn, "quote.request": NoInput,
}


# ---------------------------------------------------------------------------
# Kart
# ---------------------------------------------------------------------------
async def _listing(conn: AsyncConnection, listing_id: UUID) -> dict:
    from app.agent.match import public_listing

    x = await public_listing(conn, listing_id)
    if x is None or x.get("business") is None:
        raise FlowError("Bu sayfa ajanlara açık değil.", 404)
    cur = await conn.execute("SELECT attributes ->> 'unlisted' AS u FROM core.nodes WHERE id = %s", (listing_id,))
    r = await cur.fetchone()
    if r and r["u"] == "true":   # yalniz baglantiyla acilan sayfa: ajanlar bulamaz
        raise FlowError("Bu sayfa ajanlara açık değil.", 404)
    return x


def faces_of(listing: dict) -> list[modules.Face]:
    caps = set((listing.get("business") or {}).get("capabilities") or [])
    return [f for f in modules.faces_for(caps) if f.name in INPUTS
            and (f.name != "reviews.list" or listing.get("reviews"))]


def card(listing: dict) -> dict:
    """A2A ajan karti (AgentCard). Yetenekler sayfanin acik modullerinden."""
    from app.version import RUNNING_COMMIT

    b = listing.get("business") or {}
    pl = b.get("place") or {}
    where = " / ".join(x for x in (pl.get("city"), pl.get("district")) if x)
    desc = " · ".join(x for x in (b.get("type_label"), where) if x)
    skills = []
    for f in faces_of(listing):
        sk = {"id": f.name, "name": f.title,
              "description": f.summary + (" (insan onayi gerekir: baglanti doner)" if f.kind == "request" else ""),
              "tags": [f.name.split(".")[0], "needs-human" if f.kind == "request" else "read"],
              "inputModes": ["application/json"], "outputModes": ["application/json"]}
        if f.example:
            sk["examples"] = [f.example]
        skills.append(sk)
    return {
        "protocolVersion": PROTOCOL, "name": listing["title"][:100],
        "description": (desc + ". " if desc else "") + f"{SITE} üzerindeki işletme sayfası. Bağlayıcı adımlar "
                       "(randevu, sipariş, kiralama, mesaj) insanın kendi dokunuşuyla yapılır.",
        "url": agent_url(listing["listing_id"]), "preferredTransport": "JSONRPC", "version": str(RUNNING_COMMIT or "1"),
        "provider": {"organization": SITE, "url": base()},
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
        "defaultInputModes": ["application/json"], "defaultOutputModes": ["application/json"],
        "skills": skills,
        "documentationUrl": f"{base()}/a2a",
    }


def platform_card() -> dict:
    from app.version import RUNNING_COMMIT

    return {
        "protocolVersion": PROTOCOL, "name": SITE,
        "description": "Her iş bir denklemdir: Kim × Rol × Ne × İşlem = Sonuç. Kişi, işletme, yarı kurum, kurum ve "
                       "yapay zekâ vekili aynı ekrandan iş yapar; iş bir sonuçla kapanır. Türkçe. Her yayındaki işletme sayfasının kendi ajan kartı vardır: "
                       "/a2a/is/<sayfa-id>/.well-known/agent-card.json. Bağlayıcı adımlar insan onayıyla yapılır.",
        "url": f"{base()}/a2a", "preferredTransport": "JSONRPC", "version": str(RUNNING_COMMIT or "1"),
        "provider": {"organization": SITE, "url": base()},
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["application/json"], "defaultOutputModes": ["application/json"],
        "skills": [{"id": "business.card", "name": "İşletme sayfası ajanı",
                    "description": "Bir işletme sayfasının bağlantısındaki id ile o sayfanın ajan kartını al; müsaitlik, "
                                   "ürünler ve yorumlar oradan sorulur.",
                    "tags": ["discovery"], "examples": [f"{base()}/a2a/is/<sayfa-id>/.well-known/agent-card.json"]},
                   {"id": "job.start", "name": "İş başlatma bağlantısı",
                    "description": "Kullanıcının istediği iş için giriş sayfası: /<il>/<ilçe>/<iş-türü> ya da /<il>/<iş-türü> "
                                   "(Türkçe karakterler sadeleşir, boşluk tire olur). Tür ve konum hazır gelir; işlemi "
                                   "(teklif topla, randevu al, satın al, kirala, sat) kullanıcı seçer ve işi kendisi başlatır. "
                                   "Türlerin listesi: /llms.txt.",
                    "tags": ["discovery", "handoff"],
                    "examples": [f"{base()}/samsun/ilkadim/elektrik", f"{base()}/istanbul/konut"]}],
    }


# ---------------------------------------------------------------------------
# Yuzler
# ---------------------------------------------------------------------------
def _handoff(listing: dict, face: str, summary: str) -> dict:
    """Baglayici is: ajan yapmaz. Insanin acip kendisinin gonderecegi sayfa baglantisi."""
    sec = face.split(".")[0]
    return {"status": "needs_human", "summary": summary,
            "confirm_url": f"{listing['url']}?ajan={sec}",
            "note": "Bu istek gönderilmedi. Kullanıcı bağlantıyı açıp bilgileri kontrol eder ve kendisi gönderir; "
                    "işletme de ayrıca onaylar."}


async def run(conn: AsyncConnection, listing_id: UUID, face: str, raw: dict) -> dict:
    """Bir yuzu calistir. Girdi semaya uymazsa FlowError(422)."""
    from app.agent import booking

    listing = await _listing(conn, listing_id)
    names = {f.name for f in faces_of(listing)}
    if face not in names:
        raise FlowError("Bu sayfada böyle bir yetenek yok.", 404)
    try:
        body = INPUTS[face].model_validate(raw or {})
    except ValidationError as e:
        raise FlowError("Girdi şemaya uymuyor: " + "; ".join(
            f"{'.'.join(map(str, x['loc']))}: {x['type']}" for x in e.errors()[:5]), 422) from e
    b = listing.get("business") or {}

    if face == "page.profile":
        pl = b.get("place") or {}
        return {"name": listing["title"], "type": b.get("type_label"),
                "place": {k: pl[k] for k in ("city", "district", "neighborhood") if pl.get(k)},
                "offerings": b.get("offerings") or [], "capabilities": b.get("capabilities") or [],
                "hours": {"days": b.get("days_text"), "open": b.get("open"), "close": b.get("close")},
                "url": listing["url"], "prices_by": "business"}
    if face == "reviews.list":
        return listing.get("reviews") or {}
    if face == "order.availability":
        return listing.get("order") or {}
    if face == "rental.days":
        return await booking.rental_days(conn, listing_id, body.item)
    if face == "booking.availability":
        return await booking.availability(conn, listing_id, body.services, body.date, body.resource)

    if face == "booking.request":
        av = await booking.availability(conn, listing_id, body.services, body.date, body.resource)
        if not any(s["time"] == body.time and s["free"] for s in av["slots"]):
            raise FlowError("Bu saat boş değil.", 409)
        who = next((r["name"] for r in (listing.get("booking") or {}).get("resources", []) if r.get("key") == body.resource), None)
        return _handoff(listing, face, f"{' + '.join(body.services)} · {body.date.isoformat()} {body.time}"
                        + (f" · {who}" if who else ""))
    if face == "rental.request":
        if body.date_to < body.date_from or (body.date_to - body.date_from).days > 60:
            raise FlowError("Gün aralığı geçersiz.", 422)
        days = await booking.rental_days(conn, listing_id, body.item)
        free = {d["date"] for d in days["days"] if d["free"]}
        want = {dt.date.fromordinal(o).isoformat() for o in range(body.date_from.toordinal(), body.date_to.toordinal() + 1)}
        if not want <= free:
            raise FlowError("Bu günler boş değil.", 409)
        return _handoff(listing, face, f"{body.item} · {body.date_from.isoformat()} – {body.date_to.isoformat()}")
    if face == "order.request":
        o = listing.get("order") or {}
        items = {i["name"]: i for i in o.get("items", [])}
        for ln in body.items:
            it = items.get(ln.name)
            if it is None:
                raise FlowError(f"Kalem yok: {ln.name}", 404)
            if it.get("available") is not None and ln.qty > it["available"]:
                raise FlowError(f"Yeterli adet yok: {ln.name}", 409)
        kinds = {d.get("kind") for d in o.get("delivery", [])}
        if body.delivery and body.delivery not in kinds:
            raise FlowError("Bu teslim şekli yok.", 422)
        return _handoff(listing, face, ", ".join(f"{ln.qty} × {ln.name}" for ln in body.items)
                        + (f" · {body.delivery}" if body.delivery else ""))
    if face == "quote.request":
        return _handoff(listing, face, "Mesaj / teklif isteği")
    raise FlowError("Bu sayfada böyle bir yetenek yok.", 404)   # pragma: no cover


# ---------------------------------------------------------------------------
# JSON-RPC (message/send)
# ---------------------------------------------------------------------------
def _err(rid: Any, code: int, msg: str, data: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg, **({"data": data} if data else {})}}


def _msg(rid: Any, context_id: str | None, data: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": {
        "kind": "message", "role": "agent", "messageId": str(uuid.uuid4()),
        **({"contextId": context_id} if context_id else {}),
        "parts": [{"kind": "data", "data": data}]}}


_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")


def parse(body: Any) -> tuple[Any, str, dict, str | None] | dict:
    """Istegi coz: (id, yetenek, girdi, contextId) ya da JSON-RPC hata yaniti."""
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
        return _err(None, INVALID_REQUEST, "Geçersiz JSON-RPC isteği")
    rid = body.get("id")
    if rid is not None and not (isinstance(rid, int) or (isinstance(rid, str) and _ID.fullmatch(rid))):
        return _err(None, INVALID_REQUEST, "Geçersiz istek kimliği")
    if body["method"] != "message/send":
        return _err(rid, METHOD_NOT_FOUND, "Yalnız message/send desteklenir")
    msg = (body.get("params") or {}).get("message") if isinstance(body.get("params"), dict) else None
    if not isinstance(msg, dict) or not isinstance(msg.get("parts"), list):
        return _err(rid, INVALID_PARAMS, "params.message.parts gerekli")
    ctx = msg.get("contextId") if isinstance(msg.get("contextId"), str) and _ID.fullmatch(msg["contextId"]) else None
    data = next((p.get("data") for p in msg["parts"][:5] if isinstance(p, dict) and p.get("kind") == "data"), None)
    if not isinstance(data, dict) or not isinstance(data.get("skill"), str):
        # metin islenmez: dis ajanin serbest metni modele gitmez (dis icerik veridir)
        return _err(rid, CONTENT_TYPE_NOT_SUPPORTED, 'Yalnız veri parçası: {"kind": "data", "data": {"skill": ..., "input": {...}}}')
    inp = data.get("input") or {}
    if not isinstance(inp, dict) or len(json.dumps(inp, ensure_ascii=False)) > 4000:
        return _err(rid, INVALID_PARAMS, "input bir nesne olmalı (en çok 4 KB)")
    return rid, data["skill"][:60], inp, ctx


async def handle(conn: AsyncConnection, listing_id: UUID, body: Any) -> dict:
    p = parse(body)
    if isinstance(p, dict):
        return p
    rid, skill, inp, ctx = p
    try:
        out = await run(conn, listing_id, skill, inp)
    except FlowError as e:
        if e.status == 409:   # gecerli istek, ama saat/gun/adet bos degil: hata degil, sonuc
            return _msg(rid, ctx, {"skill": skill, "result": {"status": "unavailable", "reason": str(e)}})
        if e.status == 404 and "ajanlara" in str(e):
            return _err(rid, NOT_FOUND, str(e), {"status": 404})
        return _err(rid, INVALID_PARAMS if e.status in (404, 422) else INTERNAL, str(e), {"status": e.status})
    return _msg(rid, ctx, {"skill": skill, "result": out})
