"""Islemin icinden yazisma (115; Anayasa 13.14 i): siparisin, randevunun ve kiralamanin iki tarafi ayni konusmayi acar.

Oda = (kaydin turu, kaydin kimligi); ayrica acilmaz ve iki tarafin da hesabi vardir, baglanti gerekmez. Mesaj kurallari
is sohbetiyle aynidir (app/rooms: scan, uyari seridi); numara burada zaten islemin parcasidir, yeniden sorulmaz.
Kaydin adimlari (odendi, kargoda, iade, onaylandi) konusmada satir olarak durur ve kaydin kendisinden okunur."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app.rooms import MessageIn, ReportIn, RoomError, _one, reader_warning, scan

Kind = Literal["order", "booking"]
IST = ZoneInfo("Europe/Istanbul")
PAID = ("Bu siparişin parası kartla ödendi. Bu konuşmada senden ayrıca ödeme ya da kapora istenirse gönderme, "
        "“Şikâyet et” ile bize bildir.")


async def _record(conn: AsyncConnection, kind: str, ref: UUID) -> dict:
    """Taraflardan birinin gordugu kayit (RLS)."""
    table = {"order": "core.shop_orders", "booking": "core.bookings"}[kind]
    cur = await conn.execute(f"SELECT to_jsonb(x) - 'contact' AS x, now() > hold_until AS late FROM {table} x WHERE id = %s", (ref,))
    r = await cur.fetchone()
    if r is None:
        raise RoomError("Konuşma bulunamadı.", 404)
    return {**r["x"], "late": r["late"]}


def _lines(kind: str, r: dict) -> list[tuple[str | None, str]]:
    """Kaydin adimlari: (zaman, metin). Metin iki tarafa da aynidir."""
    st, ended = r["status"], r.get("decided_at")
    if kind == "booking":
        what = "Kiralama" if r.get("kind") == "rental" else "Randevu"
        return [(r["created_at"], f"{what} istendi."),
                (ended, {"confirmed": f"{what} onaylandı.", "declined": f"{what} isteği reddedildi.", "cancelled": f"{what} iptal edildi."}.get(st, ""))]
    paid, ship, ret = "ship_days" in (r.get("terms") or {}), r.get("shipment"), r.get("return_req")
    return [(r["created_at"], "Sipariş kartla ödendi." if paid else "Sipariş istendi."),
            (ended if not paid else None, "Sipariş onaylandı." if st == "accepted" else ""),
            (ship and ship.get("at"), f"Kargoya verildi: {ship['carrier']}, takip no {ship['no']}." if ship else ""),
            (ret and ret.get("at"), "Alıcı iade istedi." if ret else ""),
            (ret and ret.get("rejected_at"), f"Satıcı iadeyi reddetti: {ret.get('why')}" if ret else ""),
            (ended, {"fulfilled": "Teslim edildi.", "returned": "İade tamamlandı.", "cancelled": "Sipariş iptal edildi.",
                     "declined": "Sipariş isteği reddedildi."}.get(st, ""))]


def _about(kind: str, r: dict) -> str:
    """Konusmanin neyle ilgili oldugu: tek satir."""
    if kind == "order":
        from app.agent.orders import qty_text

        parts = [", ".join(qty_text(i) for i in r["items"])]
        return " · ".join(parts + ([f"{r['total_try']:,} TL".replace(",", ".")] if r.get("total_try") else []))
    at = datetime.fromisoformat(r["starts_at"]).astimezone(IST)
    return " + ".join(s["name"] for s in r["services"]) + " · " + at.strftime("%d.%m.%Y" if r.get("kind") == "rental" else "%d.%m.%Y %H:%M")


def _chips(kind: str, r: dict, side: str, said: str) -> list[dict]:
    """Hazir cevaplar kuraldir; dokununca kutuya yazilir, gonderen kisidir."""
    mine = side == "provider"
    if kind == "booking":
        out = ["Biraz gecikeceğim.", "Görüşmek üzere."] if mine else ["Biraz gecikeceğim.", "Yeri tarif eder misin?"]
    elif r.get("return_req"):
        out = ["İaden bana ulaşınca hemen tamamlayacağım."] if mine else ["İadeyi hangi kargoyla göndereyim?"]
    elif r["status"] in ("pending", "accepted") and not r.get("shipment"):
        sent = "city" in (r.get("delivery") or {})
        out = ["Siparişini hazırlıyorum."] + (["Bugün kargoya veriyorum."] if sent else ["Hazır, gelip alabilirsin."]) if mine \
            else ["Ne zaman kargoya verilir?" if sent else "Ne zaman hazır olur?"]
    else:
        out = ["Ürün eline ulaştı mı?"] if mine else ["Ürünle ilgili bir sorum var."]
    return [{"text": t} for t in out if t.lower() not in said]


async def view(conn: AsyncConnection, kind: Kind, ref: UUID) -> dict:
    r = await _one(conn, "SELECT core.work_room_view(%s, %s) AS r", (kind, ref))
    rec = await _record(conn, kind, ref)
    msgs = r["items"]
    paid = kind == "order" and "ship_days" in (rec.get("terms") or {})
    for it in msgs:
        flags = it.pop("flags", None) or []
        if paid and r["side"] == "requester" and {"iban", "prepay"} & set(flags):
            it["warn"] = PAID
        elif w := reader_warning([f for f in flags if f in ("iban", "prepay", "link")]):
            it["warn"] = w
    lines = [{"type": "record", "at": at, "text": t} for at, t in _lines(kind, rec) if at and t]
    said = " ".join(m["text"] for m in msgs).lower()
    return {"room": {**{k: v for k, v in r.items() if v is not None}, "closed": not r["open"] and not r["blocked"], "about": _about(kind, rec),
                     "items": sorted([*lines, *msgs], key=lambda i: _at(i["at"]))},
            "chips": _chips(kind, rec, r["side"], said) if r["open"] else []}


def _at(v: str) -> float:
    return datetime.fromisoformat(v).timestamp()


async def post(conn: AsyncConnection, kind: Kind, ref: UUID, body: MessageIn) -> dict:
    await _one(conn, "SELECT core.work_room_post(%s, %s, %s, %s) AS r", (kind, ref, body.text, Jsonb(scan(body.text))))
    return await view(conn, kind, ref)


async def report(conn: AsyncConnection, kind: Kind, ref: UUID, body: ReportIn) -> dict:
    return {"ok": True, "id": str(await _one(conn, "SELECT core.work_room_report(%s, %s, %s, %s) AS r", (kind, ref, body.reason, body.note)))}


async def mark(conn: AsyncConnection, kind: Kind, rows: list[dict]) -> list[dict]:
    """Liste satirlarina `unread`: konusmasi olan kayitta sayi (0 da olur). 115 kurulmamissa hicbirinde yoktur."""
    if rows:
        try:
            async with conn.transaction():
                cur = await conn.execute("SELECT * FROM core.work_room_counts(%s, %s)", (kind, [UUID(r["id"]) for r in rows]))
                n = {str(x["ref"]): x["unread"] for x in await cur.fetchall()}
        except errors.UndefinedFunction:
            return rows
        for r in rows:
            if r["id"] in n:
                r["unread"] = n[r["id"]]
    return rows


async def inbox(conn: AsyncConnection) -> list[dict]:
    """Okunmamis konusmalarim, yenisi once."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT kind, ref::text AS ref, name, unread, last_text FROM core.work_room_inbox()")
            return [dict(r) for r in await cur.fetchall()]
    except errors.UndefinedFunction:
        return []
