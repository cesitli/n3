"""Randevu takvimi (104_booking_tools.sql): isletmenin gun / hafta / ay gorunumu, elle randevu, ozet sayilar ve takvim baglantisi.

Takvim ayri bir kayit degildir: core.bookings ve sayfanin randevu ayari okunur. Google, Apple ve Outlook takvimleri bir .ics
adresini duzenli okur; adresin anahtari yalniz bir kez gosterilir (veritabaninda ozeti durur) ve isletme her an kapatir. O dosyada
musterinin numarasi hic yoktur, adi yalniz isletme "adlariyla" actiysa vardir: dosya isletmenin kendi takvim saglayicisina gider.
"""
from __future__ import annotations

import hashlib
import secrets
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.agent import booking
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.config import get_settings
from app.llm.redact import redact
from app.phone import normalize_tr_mobile
from app.tools.registry import ToolContext, run_tool

TZ = booking.TZ
MAX_SPAN = 100          # tek istekte en cok gun
MAX_ROWS = 2000
FEED_YEARS = 3
SCOPE = "calendar.read"


class ServiceIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    minutes: Annotated[int, Field(ge=5, le=480)]
    price_try: Annotated[int | None, Field(ge=0, le=1_000_000)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AddIn(BaseModel):
    """Isletmenin elle yazdigi randevu: kime / ne icin, gun, saat; numara ve not istege bagli."""
    listing_id: UUID
    services: Annotated[list[ServiceIn], Field(min_length=1, max_length=5)]
    day: date
    time: Annotated[str, Field(pattern=booking._HHMM)]
    name: Annotated[str, Field(min_length=2, max_length=60)]
    phone: Annotated[str, Field(max_length=24)] = ""
    note: Annotated[str, Field(max_length=280)] = ""
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    party: Annotated[int, Field(ge=1, le=booking.MAX_SEATS)] = 1
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


async def _pages(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Randevu ya da kiralama alan sayfalarim (yayindan kalkmis olsa da randevusu varsa)."""
    cur = await conn.execute(
        """SELECT n.id, n.name, n.attributes, n.status = 'active' AND (n.attributes ->> 'expires_at')::timestamptz > now() AS live
             FROM core.nodes n
            WHERE n.owner_id = %(me)s AND n.kind = 'listing'
              AND (jsonb_typeof(n.attributes -> 'booking') = 'object' OR jsonb_typeof(n.attributes -> 'rental') = 'object')
              AND (n.status = 'active' OR EXISTS (SELECT 1 FROM core.bookings b WHERE b.listing_id = n.id AND b.ends_at > now() - interval '90 days'))
            ORDER BY live DESC, n.created_at DESC LIMIT 20""", {"me": owner_id})
    return await cur.fetchall()


def _page(n: dict) -> dict:
    a = n["attributes"] or {}
    b = a.get("booking") or {}
    return {"listing_id": str(n["id"]), "name": n["name"], "live": n["live"], "slots": bool(b),
            "services": [{k: s[k] for k in ("name", "minutes", "price_try", "seats") if k in s} for s in b.get("services") or []],
            "special": b.get("special") or [], "waitlist": bool(b.get("waitlist")),
            "rentals": [x["name"] for x in (a.get("rental") or {}).get("items") or []],
            "resources": [{k: r[k] for k in ("key", "name", "days", "open", "close", "off", "prices") if r.get(k)} for r in b.get("resources") or []],
            "days": b.get("days") or [], "open": b.get("open"), "close": b.get("close"), "step": b.get("step", 30), "off": b.get("off") or [],
            "capacity": int(b.get("capacity") or 1)}


def summary(rows: list[dict]) -> dict:
    """Secilen araligin sayilari. Tutar yalniz isletmenin fiyat yazdigi onayli randevulardan toplanir (fiyat tahmini yok)."""
    ok = [r for r in rows if r["status"] == "confirmed"]
    top = Counter(s for r in ok for s in r["services"])
    days = Counter(datetime.fromisoformat(r["starts_at"]).isoweekday() for r in ok)
    who = Counter(r["resource"] for r in ok if r.get("resource"))
    return {"confirmed": len(ok), "pending": sum(r["status"] == "pending" for r in rows), "cancelled": sum(r["status"] == "cancelled" for r in rows),
            "minutes": sum(r["minutes"] for r in ok if r["kind"] == "slot"),
            "income_try": sum(r["price_try"] for r in ok if r["price_try"] is not None), "unpriced": sum(r["price_try"] is None for r in ok),
            "top": [{"name": k, "count": n} for k, n in top.most_common(3)], "team": [{"name": k, "count": n} for k, n in who.most_common(5)],
            "busy_day": booking.DAY_LONG[days.most_common(1)[0][0] - 1] if days else None}


async def view(conn: AsyncConnection, owner_id: UUID, start: date, end: date, listing_id: UUID | None = None) -> dict:
    """Takvim: araliktaki butun randevular (iptaller dahil; ekran izgarada gostermez, listede gosterir) ve araligin ozeti."""
    if not timedelta(0) <= end - start <= timedelta(days=MAX_SPAN):
        raise FlowError(f"en çok {MAX_SPAN} günlük aralık açılır", 422)
    pages = await _pages(conn, owner_id)
    page = next((p for p in pages if p["id"] == listing_id), None) if listing_id else next(iter(pages), None)
    if listing_id and page is None:
        raise FlowError("Bu sayfa bulunamadı.", 404)
    out = {"pages": [{"listing_id": str(p["id"]), "name": p["name"]} for p in pages], "page": _page(page) if page else None,
           "today": datetime.now(TZ).date().isoformat(), "from": start.isoformat(), "to": end.isoformat(), "rows": [], "summary": None, "link": None, "waits": []}
    if page is None:
        return out
    lo, hi = datetime.combine(start, time(0), TZ), datetime.combine(end + timedelta(days=1), time(0), TZ)
    cur = await conn.execute(
        f"""SELECT b.*, NULL AS business, {booking._MOVES_AT} FROM core.bookings b
             WHERE b.owner_id = %s AND b.listing_id = %s AND b.starts_at < %s AND b.ends_at > %s
               AND NOT (b.status = 'cancelled' AND EXISTS (SELECT 1 FROM core.bookings x WHERE x.moves = b.id AND x.status <> 'cancelled'))
             ORDER BY b.starts_at, b.id LIMIT %s""", (owner_id, page["id"], hi, lo, MAX_ROWS))
    rows = [booking._row(b, owner_id) for b in await cur.fetchall()]
    return {**out, "rows": rows, "summary": summary(rows), "waits": await booking.waits(conn, owner_id, listing_id=page["id"]), "link": await link_state(conn, owner_id, page["id"])}


async def summary_today(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panelim ve sol kenardaki arac: bugun kac randevu var, kaci onay bekliyor. Randevu sayfasi yoksa None."""
    today = datetime.combine(datetime.now(TZ).date(), time(0), TZ)
    cur = await conn.execute(
        """SELECT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id = %(me)s AND n.kind = 'listing' AND n.status = 'active'
                             AND jsonb_typeof(n.attributes -> 'booking') = 'object') AS page,
                  count(*) FILTER (WHERE b.status = 'confirmed' AND b.starts_at < %(end)s) AS today,
                  count(*) FILTER (WHERE b.status = 'pending' AND b.hold_until > now()) AS pending
             FROM (SELECT 1) one LEFT JOIN core.bookings b ON b.owner_id = %(me)s AND b.kind = 'slot' AND b.starts_at >= %(day)s""",
        {"me": owner_id, "day": today, "end": today + timedelta(days=1)})
    r = await cur.fetchone()
    return {"today": r["today"], "pending": r["pending"]} if r["page"] or r["today"] or r["pending"] else None


async def add(conn: AsyncConnection, owner_id: UUID, body: AddIn, *, verified: bool) -> dict:
    phone = ""
    if body.phone:
        try:
            phone = normalize_tr_mobile(body.phone)
        except ValueError as e:
            raise FlowError(str(e), 422) from e
    for x in (body.name, body.note, *(s.name for s in body.services)):
        try:
            _check_text(x)
        except ValueError as e:
            raise FlowError(str(e), 422) from e
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, verified=verified, actor="user", user_confirmed=True)
    bid = await run_tool(ctx, "add_booking", {
        "listing_id": body.listing_id, "services": [s.model_dump() for s in body.services],
        "starts_at": datetime.combine(body.day, time(*map(int, body.time.split(":"))), TZ),
        "contact": {"name": " ".join(body.name.split()), "phone": phone, "note": redact(body.note)}, "resource": body.resource,
        **({"party": body.party} if body.party > 1 else {})})
    return {"ok": True, "booking_id": str(bid)}


# --- Takvim baglantisi (.ics aboneligi) ----------------------------------------------------------------
async def link_state(conn: AsyncConnection, owner_id: UUID, listing_id: UUID) -> dict | None:
    cur = await conn.execute(
        """SELECT created_at, meta FROM core.auth_tokens WHERE owner_id = %s AND token_type = 'api_key' AND meta ->> 'calendar' = %s
              AND revoked_at IS NULL AND expires_at > now() ORDER BY created_at DESC LIMIT 1""", (owner_id, str(listing_id)))
    r = await cur.fetchone()
    return {"since": r["created_at"].astimezone(TZ).isoformat(), "names": bool(r["meta"].get("names"))} if r else None


async def link_off(conn: AsyncConnection, owner_id: UUID, listing_id: UUID) -> dict:
    await conn.execute(
        """UPDATE core.auth_tokens SET revoked_at = now() WHERE owner_id = %s AND token_type = 'api_key' AND meta ->> 'calendar' = %s
              AND revoked_at IS NULL""", (owner_id, str(listing_id)))
    return {"link": None}


async def link_new(conn: AsyncConnection, owner_id: UUID, listing_id: UUID, *, names: bool) -> dict:
    """Yeni adres; eskisi calismaz olur. Adres yalniz bu cevapta doner."""
    if not any(p["id"] == listing_id for p in await _pages(conn, owner_id)):
        raise FlowError("Bu sayfa bulunamadı.", 404)
    await link_off(conn, owner_id, listing_id)
    token = secrets.token_urlsafe(32)
    await conn.execute(
        """INSERT INTO core.auth_tokens (owner_id, token_hash, token_type, scopes, meta, expires_at)
           VALUES (%s, %s, 'api_key', %s, %s, now() + make_interval(years => %s))""",
        (owner_id, hashlib.sha256(token.encode()).digest(), [SCOPE], Jsonb({"calendar": str(listing_id), "names": names}), FEED_YEARS))
    return {"url": f"{get_settings().public_base_url.rstrip('/')}/takvim/{token}.ics", "link": await link_state(conn, owner_id, listing_id)}


async def feed(conn: AsyncConnection, token: str) -> str | None:
    """Takvim uygulamasinin okudugu dosya; anahtar gecersizse None."""
    cur = await conn.execute("SELECT * FROM core.calendar_feed(%s)", (token,))
    rows = await cur.fetchall()
    if not rows:
        return None
    events = [event(r["id"], r["starts_at"], r["ends_at"], " · ".join(x for x in (_what(r["services"]), r["resource"], r["customer"]) if x),
                    stamp=r["changed_at"], all_day=r["kind"] == "rental") for r in rows if r["id"]]
    return ics(events, rows[0]["page"])


async def one(conn: AsyncConnection, owner_id: UUID, booking_id: UUID) -> tuple[dict, str]:
    """Taraflardan birinin tek randevusu: (alanlar, .ics). Musteride bir gun ve iki saat once hatirlatma vardir."""
    cur = await conn.execute(
        """SELECT b.*, n.name AS page, n.attributes AS a FROM core.bookings b LEFT JOIN core.nodes n ON n.id = b.listing_id
            WHERE b.id = %s AND b.status = 'confirmed' AND %s IN (b.owner_id, b.customer_id)""", (booking_id, owner_id))
    if not (b := await cur.fetchone()):
        raise FlowError("Randevu bulunamadı ya da onaylanmadı.", 404)
    a = b["a"] or {}
    mine = b["owner_id"] == owner_id
    p = a.get("place") or {}
    where = b["meet_url"] or (a.get("contact") or {}).get("address") or " / ".join(x for x in (p.get("neighborhood"), p.get("district"), p.get("city")) if x)
    title = f"{_what(b['services'])} · {(b['contact'] or {}).get('name') if mine else b['page'] or 'Randevu'}"
    note = "\n".join(x for x in ((b["resource"] or {}).get("name"), f"Görüşme bağlantısı: {b['meet_url']}" if b["meet_url"] else None,
                                 None if mine else booking.share_url(b["listing_id"])) if x)
    ev = event(b["id"], b["starts_at"], b["ends_at"], title, stamp=b["updated_at"], note=note, where=where, alarms=("P1D", "PT2H"),
               all_day=b["kind"] == "rental")
    return {"title": title, "note": note, "where": where}, ics([ev], b["page"] or "Randevu")


def _what(services: list[dict]) -> str:
    return " + ".join(str(s.get("name") or "") for s in services or []) or "Randevu"


# --- iCalendar (RFC 5545) -------------------------------------------------------------------------------
def _esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Satir en cok 75 sekizli; Turkce harf ortadan bolunmez."""
    out, cur, n = [], "", 0
    for ch in line:
        w = len(ch.encode())
        if n + w > 74:
            out.append(cur)
            cur, n = " ", 1
        cur, n = cur + ch, n + w
    return "\r\n".join([*out, cur])


def _utc(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def event(uid: UUID, start: datetime, end: datetime, title: str, *, stamp: datetime, note: str = "", where: str = "",
          alarms: tuple[str, ...] = (), all_day: bool = False) -> list[str]:
    when = ([f"DTSTART;VALUE=DATE:{start.astimezone(TZ):%Y%m%d}", f"DTEND;VALUE=DATE:{end.astimezone(TZ):%Y%m%d}"] if all_day
            else [f"DTSTART:{_utc(start)}", f"DTEND:{_utc(end)}"])
    out = ["BEGIN:VEVENT", f"UID:{uid}@n3", f"DTSTAMP:{_utc(stamp)}", f"LAST-MODIFIED:{_utc(stamp)}", *when, f"SUMMARY:{_esc(title)}"]
    if note:
        out.append(f"DESCRIPTION:{_esc(note)}")
    if where:
        out.append(f"LOCATION:{_esc(where)}")
    for t in alarms:
        out += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(title)}", f"TRIGGER:-{t}", "END:VALARM"]
    return [*out, "END:VEVENT"]


def ics(events: list[list[str]], name: str) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//N3//Randevu//TR", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             f"X-WR-CALNAME:{_esc(name)}", "X-WR-TIMEZONE:Europe/Istanbul", "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H",
             *(x for e in events for x in e), "END:VCALENDAR"]
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
