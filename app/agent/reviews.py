"""Dogrulanmis yorumlar (db/migrations/013_reviews.sql).

Yalniz isletmenin onayladigi ve saati gecmis randevunun ya da teslim edilmis siparisin musterisi, o is icin
bir kez puan (1-5) ve kisa not birakir. Sayfada yazanin kimligi gorunmez. Isletme yorumu silemez; bir kez
kisa yanit yazar. Model yorum uretmez, ozetlemez, puan vermez (Sozlesmeler: compare_quotes puan uretmez; onerisi acik cekirdek kurali).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection, errors

from app import limits
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.llm.redact import redact
from app.tools.registry import ToolContext, ToolDenied, run_tool

SOURCE_LABELS = {"booking": "randevu", "order": "sipariş", "match": "tamamlanan iş"}
WINDOW = timedelta(days=30)


def db_error(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.UniqueViolation):
        return FlowError("Bu iş ya da işletme için zaten yorum bıraktın.", 409)
    if isinstance(e, errors.InsufficientPrivilege) and "meslek" in msg:
        return FlowError("Bu meslekte puan ve yorum alınmıyor.", 409)
    if isinstance(e, errors.InsufficientPrivilege) and "kendi" in msg:
        return FlowError("Kendi işletmene puan veremezsin.", 403)
    if isinstance(e, errors.NoDataFound):
        return FlowError("Yorum yalnız tamamlanmış randevu, teslim edilmiş sipariş ya da iki tarafın onayladığı iş için bırakılır.", 404)
    if isinstance(e, errors.InvalidParameterValue):
        if "suresi" in msg:
            return FlowError("Bu iş için yorum süresi (30 gün) geçti.", 409)
        return FlowError("Puan 1-5 arası olmalı; notta bağlantı olamaz (en çok 200 karakter).", 422)
    raise e


def clean_note(note: str | None) -> str | None:
    """Not: tek satir, en cok 200 karakter; telefon/e-posta maskelenir, baglanti/HTML reddedilir."""
    t = " ".join((note or "").split())[:200]
    if not t:
        return None
    try:
        _check_text(t)
    except ValueError as e:
        raise FlowError("Notta bağlantı veya HTML olamaz.", 422) from e
    return redact(t)


async def leave(conn: AsyncConnection, owner_id: UUID, source: str, source_id: UUID, rating: int,
                note: str | None) -> dict:
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, actor="user", user_confirmed=True)
    try:
        rid = await run_tool(ctx, "leave_review", {"source": source, "source_id": source_id, "rating": rating,
                                                   "note": clean_note(note)})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True, "review_id": str(rid)}


async def reply(conn: AsyncConnection, owner_id: UUID, review_id: UUID, text: str) -> dict:
    t = clean_note(text)
    if not t:
        raise FlowError("Yanıt boş olamaz.", 422)
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, actor="user", user_confirmed=True)
    try:
        await run_tool(ctx, "reply_review", {"review_id": review_id, "reply": t})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True}


async def public(conn: AsyncConnection, listing_id: UUID, limit: int = 10) -> dict | None:
    """Sayfanin yorumlari: ortalama, sayi, son yorumlar (yazanin kimligi yok). Yorum yoksa None."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.listing_reviews(%s, %s)", (listing_id, limit))
            rows = await cur.fetchall()
    except errors.UndefinedFunction:   # 013 kurulmamis
        return None
    if not rows or "review" in await limits.of_node(conn, listing_id):      # kisit sonradan konduysa eski puan da gorunmez (106)
        return None
    return {"avg": float(rows[0]["avg"]), "count": rows[0]["n"],
            "items": [{"rating": r["rating"], "note": r["note"], "reply": r["reply"],
                       "source": SOURCE_LABELS.get(r["source"], r["source"]), "date": r["created_at"].date().isoformat()}
                      for r in rows]}


async def for_business(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None) -> list[dict]:
    """Isletmenin sayfasina gelen yorumlar (yanit icin id'li). Yazanin kimligi isletmeye de gosterilmez."""
    if listing_id is None:
        return []
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.my_place_reviews(%s)", (listing_id,))   # rehberdeki kaydinin yorumlari dahil (103)
            rows = await cur.fetchall()
    except errors.UndefinedFunction:   # 103 kurulmamis
        rows = None
    try:
        if rows is None:
            async with conn.transaction():
                cur = await conn.execute(
                    """SELECT id, rating, note, reply, source, created_at FROM core.reviews
                        WHERE owner_id = %s AND listing_id = %s AND status = 'visible'
                        ORDER BY created_at DESC LIMIT 30""", (owner_id, listing_id))
                rows = await cur.fetchall()
    except errors.UndefinedTable:
        return []
    return [{"id": str(r["id"]), "rating": r["rating"], "note": r["note"], "reply": r["reply"],
             "source": SOURCE_LABELS.get(r["source"], r["source"]), "date": r["created_at"].date().isoformat()}
            for r in rows]


async def reviewed(conn: AsyncConnection, owner_id: UUID) -> set[str]:
    """Bu kullanicinin yorum biraktigi randevu/siparis kimlikleri."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT source_id FROM core.reviews WHERE reviewer_id = %s", (owner_id,))
            return {str(r["source_id"]) for r in await cur.fetchall()}
    except errors.UndefinedTable:
        return set()


async def for_job(conn: AsyncConnection, intent_id: UUID, done: set[str]) -> dict | None:
    """Kapanan isin puan verilebilecek isletmesi: rehberden secilmis ve sonucu iki tarafca onaylanmissa (103)."""
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT n.id, n.name, m.done_at FROM core.match_place(%s) m JOIN core.nodes n ON n.id = m.place_id""", (intent_id,))
            r = await cur.fetchone()
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return None
    if r is None or "review" in await limits.of_node(conn, r["id"]):
        return None
    return {"name": r["name"], "done": str(intent_id) in done,
            "can": str(intent_id) not in done and datetime.now(timezone.utc) - r["done_at"] < WINDOW}


def mark_reviewable(bookings: list[dict], orders: list[dict], done: set[str], now: datetime | None = None) -> None:
    """Panel: yorum birakilabilecek isler (onayli ve bitmis randevu, teslim edilmis siparis; 30 gun icinde)."""
    now = now or datetime.now(timezone.utc)
    for b in bookings:
        end = datetime.fromisoformat(b["starts_at"]) + timedelta(minutes=int(b.get("minutes") or 0))
        b["can_review"] = (b["status"] == "confirmed" and end < now and now - end < WINDOW and b["id"] not in done)
    for o in orders:
        o["can_review"] = o["status"] == "fulfilled" and o["id"] not in done
