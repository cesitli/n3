"""Randevu araclari (Sozlesmeler 8: create_hold L2, confirm_booking L3).

Cifte randevuyu, saat/gun kurallarini ve hizmet surelerini veritabani fonksiyonlari denetler
(db/migrations/005_bookings.sql); burasi yalniz seviye ve iz kaydi saglar.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from psycopg import errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.tools.registry import Level, ToolContext, register


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HoldIn(_In):
    listing_id: UUID
    services: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(min_length=1, max_length=5)]
    starts_at: datetime
    contact: dict
    intent_id: UUID | None = None
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None


@register("create_hold", Level.L2, HoldIn, "randevu istegi: saati isletme cevaplayana kadar (en cok 24 saat) tutar")
async def create_hold(ctx: ToolContext, a: HoldIn) -> UUID:
    from app.agent.booking import db_error

    try:
        async with ctx.conn.transaction():
            if a.resource is None:   # 011 kurulmamis olsa da calisir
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
