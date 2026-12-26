"""Randevu araclari (Sozlesmeler 8: create_hold L2, confirm_booking L3).

Cifte randevuyu, saat/gun kurallarini ve hizmet surelerini veritabani fonksiyonlari denetler
(db/migrations/005_bookings.sql); burasi yalniz seviye ve iz kaydi saglar.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from psycopg import errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.tools.registry import Level, PhoneRequired, ToolContext, register


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HoldOpts(_In):
    party: Annotated[int, Field(ge=1, le=50)] = 1
    extras: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=5)] = []
    series: UUID | None = None


class HoldIn(_In):
    listing_id: UUID
    services: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(min_length=1, max_length=5)]
    starts_at: datetime
    contact: dict
    intent_id: UUID | None = None
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    moves: UUID | None = None   # saat degisikligi: yerine gecmek istedigi kendi randevusu (104)
    opts: HoldOpts | None = None   # kisi sayisi, ek hizmetler, tekrar (105)


@register("create_hold", Level.L2, HoldIn, "randevu istegi: saati isletme cevaplayana kadar (en cok 24 saat) tutar")
async def create_hold(ctx: ToolContext, a: HoldIn) -> UUID:
    from app.agent.booking import db_error, require_form

    await require_form(ctx.conn, a.listing_id)
    try:
        async with ctx.conn.transaction():
            if a.opts is not None:
                cur = await ctx.conn.execute("SELECT core.request_booking(%s, %s, %s, %s, %s, %s, %s, %s) AS id",
                                             (a.listing_id, Jsonb(a.services), a.starts_at, Jsonb(a.contact),
                                              a.intent_id, a.resource, a.moves, Jsonb(a.opts.model_dump(mode="json", exclude_none=True))))
            elif a.moves is not None:
                cur = await ctx.conn.execute("SELECT core.request_booking(%s, %s, %s, %s, %s, %s, %s) AS id",
                                             (a.listing_id, Jsonb(a.services), a.starts_at, Jsonb(a.contact),
                                              a.intent_id, a.resource, a.moves))
            elif a.resource is None:   # 011 kurulmamis olsa da calisir
                cur = await ctx.conn.execute("SELECT core.request_booking(%s, %s, %s, %s, %s) AS id",
                                             (a.listing_id, Jsonb(a.services), a.starts_at, Jsonb(a.contact),
                                              a.intent_id))
            else:
                cur = await ctx.conn.execute("SELECT core.request_booking(%s, %s, %s, %s, %s, %s) AS id",
                                             (a.listing_id, Jsonb(a.services), a.starts_at, Jsonb(a.contact),
                                              a.intent_id, a.resource))
            return (await cur.fetchone())["id"]
    except errors.Error as e:
        raise db_error(e) from e


class RentalIn(_In):
    listing_id: UUID
    item: Annotated[str, Field(min_length=1, max_length=40)]
    date_from: date
    date_to: date
    contact: dict
    intent_id: UUID | None = None


@register("create_rental", Level.L2, RentalIn,
          "kiralama istegi: gun araligini isletme cevaplayana kadar (en cok 24 saat) tutar")
async def create_rental(ctx: ToolContext, a: RentalIn) -> UUID:
    from app.agent.booking import db_error, require_form

    await require_form(ctx.conn, a.listing_id)
    try:
        async with ctx.conn.transaction():
            cur = await ctx.conn.execute("SELECT core.request_rental(%s, %s, %s, %s, %s, %s) AS id",
                                         (a.listing_id, a.item, a.date_from, a.date_to, Jsonb(a.contact),
                                          a.intent_id))
            return (await cur.fetchone())["id"]
    except errors.Error as e:
        raise db_error(e) from e


class BookingIn(_In):
    booking_id: UUID


async def _decide(ctx: ToolContext, booking_id: UUID, accept: bool) -> str:
    from app.agent.booking import db_error

    try:
        async with ctx.conn.transaction():
            cur = await ctx.conn.execute("SELECT core.decide_booking(%s, %s) AS st", (booking_id, accept))
            return (await cur.fetchone())["st"]
    except errors.Error as e:
        raise db_error(e) from e


@register("confirm_booking", Level.L3, BookingIn, "isletmenin randevu onayi (kesinlesmis kayit; acik onay)")
async def confirm_booking(ctx: ToolContext, a: BookingIn) -> str:
    return await _decide(ctx, a.booking_id, True)


@register("decline_booking", Level.L1, BookingIn, "isletmenin randevu istegini reddetmesi (saat bosa cikar)")
async def decline_booking(ctx: ToolContext, a: BookingIn) -> str:
    return await _decide(ctx, a.booking_id, False)


@register("cancel_booking", Level.L1, BookingIn, "gelecekteki randevuyu iptal (iki taraf da)")
async def cancel_booking(ctx: ToolContext, a: BookingIn) -> str:
    from app.agent.booking import db_error

    try:
        async with ctx.conn.transaction():
            cur = await ctx.conn.execute("SELECT core.cancel_booking(%s) AS st", (a.booking_id,))
            return (await cur.fetchone())["st"]
    except errors.Error as e:
        raise db_error(e) from e


class OwnServiceIn(_In):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    minutes: Annotated[int, Field(ge=5, le=480)]
    price_try: Annotated[int | None, Field(ge=0, le=1_000_000)] = None


class OwnBookingIn(_In):
    listing_id: UUID
    services: Annotated[list[OwnServiceIn], Field(min_length=1, max_length=5)]
    starts_at: datetime
    contact: dict
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    party: Annotated[int, Field(ge=1, le=50)] = 1


@register("add_booking", Level.L1, OwnBookingIn, "isletmenin kendi takvimine elle yazdigi randevu (telefonla gelen, toplanti)")
async def add_booking(ctx: ToolContext, a: OwnBookingIn) -> UUID:
    from app.agent.booking import db_error

    try:
        async with ctx.conn.transaction():
            args = (a.listing_id, Jsonb([s.model_dump(exclude_none=True) for s in a.services]), a.starts_at, Jsonb(a.contact), a.resource)
            cur = await ctx.conn.execute("SELECT core.add_booking(%s, %s, %s, %s, %s, %s) AS id", (*args, a.party)) if a.party > 1 \
                else await ctx.conn.execute("SELECT core.add_booking(%s, %s, %s, %s, %s) AS id", args)
            return (await cur.fetchone())["id"]
    except errors.Error as e:
        raise db_error(e) from e


class WaitIn(_In):
    listing_id: UUID
    services: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(min_length=1, max_length=5)]
    day: date
    contact: dict
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    party: Annotated[int, Field(ge=1, le=50)] = 1


class WaitOutIn(_In):
    wait_id: UUID


async def _wait(ctx: ToolContext, sql: str, args: tuple):
    from app.agent.booking import db_error

    try:
        async with ctx.conn.transaction():
            return (await (await ctx.conn.execute(sql, args)).fetchone())["r"]
    except errors.Error as e:
        raise db_error(e) from e


@register("join_waitlist", Level.L2, WaitIn, "dolu gune bekleme listesi (saat tutmaz; musteri her an cikar)")
async def join_waitlist(ctx: ToolContext, a: WaitIn) -> UUID:
    return await _wait(ctx, "SELECT core.join_wait(%s, %s::text[], %s, %s, %s, %s) AS r",
                       (a.listing_id, a.services, a.day, Jsonb(a.contact), a.resource, a.party))


@register("leave_waitlist", Level.L1, WaitOutIn, "bekleme listesinden cikma (musteri ya da isletme)")
async def leave_waitlist(ctx: ToolContext, a: WaitOutIn) -> bool:
    return await _wait(ctx, "SELECT core.leave_wait(%s) AS r", (a.wait_id,))


class DepositIn(BookingIn):
    paid: bool


@register("mark_deposit", Level.L1, DepositIn, "isletme: kapora hesabima geldi isareti (para platformdan gecmez)")
async def mark_deposit(ctx: ToolContext, a: DepositIn) -> None:
    from app.agent.booking import db_error

    try:
        async with ctx.conn.transaction():
            await ctx.conn.execute("SELECT core.deposit_paid(%s, %s)", (a.booking_id, a.paid))
    except errors.Error as e:
        raise db_error(e) from e


class MoveIn(BookingIn):
    starts_at: datetime
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None


@register("move_booking", Level.L3, MoveIn, "isletmenin onayli randevunun saatini degistirmesi (musteri gorur, iptal edebilir; acik onay)")
async def move_booking(ctx: ToolContext, a: MoveIn) -> None:
    from app.agent.booking import db_error

    try:
        async with ctx.conn.transaction():
            await ctx.conn.execute("SELECT core.move_booking(%s, %s, %s)", (a.booking_id, a.starts_at, a.resource))
    except errors.Error as e:
        raise db_error(e) from e


# ---------------------------------------------------------------------------
# Siparis araclari (db/migrations/012_orders.sql): stok ve fiyat veritabaninda denetlenir.
# ---------------------------------------------------------------------------
class OrderItemIn(_In):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    qty: Annotated[int, Field(ge=1, le=999)]


class OrderHoldIn(_In):
    listing_id: UUID
    items: Annotated[list[OrderItemIn], Field(min_length=1, max_length=20)]
    delivery: Literal["pickup", "delivery", "cargo"]
    contact: dict
    intent_id: UUID | None = None


class OrderIn(_In):
    order_id: UUID


async def _order_call(ctx: ToolContext, sql: str, args: tuple) -> str:
    from app.agent.orders import db_error

    try:
        async with ctx.conn.transaction():
            cur = await ctx.conn.execute(sql, args)
            return (await cur.fetchone())["r"]
    except errors.Error as e:
        raise db_error(e) from e


@register("create_order", Level.L2, OrderHoldIn, "siparis istegi: adedi isletme cevaplayana kadar (en cok 24 saat) tutar")
async def create_order(ctx: ToolContext, a: OrderHoldIn) -> UUID:
    return await _order_call(ctx, "SELECT core.request_order(%s, %s, %s, %s, %s) AS r",
                             (a.listing_id, Jsonb([i.model_dump() for i in a.items]), a.delivery, Jsonb(a.contact),
                              a.intent_id))


@register("start_purchase", Level.L1, OrderHoldIn, "kartla satin almayi baslatir: adedi odeme suresince tutar; odenmeden saticiya bir sey gitmez")
async def start_purchase(ctx: ToolContext, a: OrderHoldIn) -> UUID:
    return await create_order(ctx, a)


@register("accept_order", Level.L3, OrderIn, "isletmenin siparis onayi (stoktan duser; acik onay)")
async def accept_order(ctx: ToolContext, a: OrderIn) -> str:
    return await _order_call(ctx, "SELECT core.decide_order(%s, true) AS r", (a.order_id,))


@register("decline_order", Level.L1, OrderIn, "isletmenin siparis istegini reddetmesi (adet bosa cikar)")
async def decline_order(ctx: ToolContext, a: OrderIn) -> str:
    return await _order_call(ctx, "SELECT core.decide_order(%s, false) AS r", (a.order_id,))


@register("fulfill_order", Level.L1, OrderIn, "isletme: siparis teslim edildi")
async def fulfill_order(ctx: ToolContext, a: OrderIn) -> str:
    return await _order_call(ctx, "SELECT core.fulfill_order(%s) AS r", (a.order_id,))


@register("cancel_order", Level.L1, OrderIn, "siparis iptali (iki taraf; onayliysa adet stoga doner)")
async def cancel_order(ctx: ToolContext, a: OrderIn) -> str:
    return await _order_call(ctx, "SELECT core.cancel_order(%s) AS r", (a.order_id,))


# ---------------------------------------------------------------------------
# Dogrulanmis yorum araclari (db/migrations/013_reviews.sql)
# ---------------------------------------------------------------------------
class ReviewIn(_In):
    source: Literal["booking", "order", "match"]
    source_id: UUID
    rating: Annotated[int, Field(ge=1, le=5)]
    note: Annotated[str | None, Field(max_length=200)] = None


class ReplyIn(_In):
    review_id: UUID
    reply: Annotated[str, Field(min_length=1, max_length=200)]


async def _review_call(ctx: ToolContext, sql: str, args: tuple):
    from app.agent.reviews import db_error

    try:
        async with ctx.conn.transaction():
            cur = await ctx.conn.execute(sql, args)
            return (await cur.fetchone())["r"]
    except errors.InsufficientPrivilege as e:
        if "numarani" in str(e.diag.message_primary):
            raise PhoneRequired("Puan vermek için telefonunu bir kez doğrula.") from e
        raise db_error(e) from e
    except errors.Error as e:
        raise db_error(e) from e


@register("leave_review", Level.L1, ReviewIn, "dogrulanmis yorum: yalniz tamamlanmis randevu, siparis ya da iki tarafca onaylanmis isin musterisi, bir kez")
async def leave_review(ctx: ToolContext, a: ReviewIn) -> UUID:
    return await _review_call(ctx, "SELECT core.leave_review(%s, %s, %s, %s) AS r",
                              (a.source, a.source_id, a.rating, a.note))


@register("reply_review", Level.L1, ReplyIn, "isletmenin yoruma bir kez kisa yaniti")
async def reply_review(ctx: ToolContext, a: ReplyIn) -> None:
    await _review_call(ctx, "SELECT core.reply_review(%s, %s) AS r", (a.review_id, a.reply))
