"""Veritabani havuzu ve sahip-kapsamli islemler.

Kural (Anayasa 2): her istek kendi islemi icinde `SET LOCAL app.owner_id` yapar.
set_config(..., true) islem-yereldir; PgBouncer islem moduyla uyumludur.
Ayar yoksa RLS hicbir satir gostermez (varsayilan-red).
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import AsyncIterator
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import get_settings

_pool: AsyncConnectionPool | None = None
_pay_pool: AsyncConnectionPool | None = None

# Kurum adina calisirken isi yapan kisi (039). Istek basinda oturumdan kurulur; kisinin kendi kapsamindaki
# islemlerde (owner_id == kisi) yazilmaz, boylece kisi kendi adina calisir.
_ACTOR: ContextVar[UUID | None] = ContextVar("n3_actor", default=None)


def set_actor(actor_id: UUID | None) -> None:
    _ACTOR.set(actor_id)


async def open_pool() -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        s = get_settings()
        _pool = AsyncConnectionPool(
            s.database_url,
            min_size=s.db_pool_min,
            max_size=s.db_pool_max,
            # PgBouncer islem modu: hazir ifade onbellegini kapat.
            kwargs={"row_factory": dict_row, "prepare_threshold": None, "autocommit": False},
            open=False,
        )
        await _pool.open(wait=True)
    return _pool


async def close_pool() -> None:
    global _pool, _pay_pool
    if _pool is not None:
        await _pool.close()
        _pool = None
    if _pay_pool is not None:
        await _pay_pool.close()
        _pay_pool = None


class PaymentsDisabled(RuntimeError):
    """N3_PAYMENTS_DATABASE_URL yok: odeme bildirimi islenemez."""


@asynccontextmanager
async def payments_tx() -> AsyncIterator[AsyncConnection]:
    """Odeme bildirimi islemi (n3_payments rolu, sahip baglami yok). Yalniz imzasi dogrulanmis bildirimden sonra:
    core.payment_settle, core.card_refund_settle, core.payment_invoice_set."""
    global _pay_pool
    s = get_settings()
    if not s.payments_database_url:
        raise PaymentsDisabled("odeme bildirimi baglantisi yok")
    if _pay_pool is None:
        _pay_pool = AsyncConnectionPool(
            s.payments_database_url, min_size=0, max_size=4,
            kwargs={"row_factory": dict_row, "prepare_threshold": None, "autocommit": False}, open=False)
        await _pay_pool.open(wait=False)
    async with _pay_pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.owner_id', '', true)")
            yield conn


@asynccontextmanager
async def owner_tx(owner_id: UUID | str) -> AsyncIterator[AsyncConnection]:
    """Sahip baglamli islem. Cikista commit, hata olursa rollback."""
    pool = await open_pool()
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.owner_id', %s, true)", (str(owner_id),))
            actor = _ACTOR.get()
            if actor is not None and str(actor) != str(owner_id):
                await conn.execute("SELECT set_config('app.actor_id', %s, true)", (str(actor),))
            yield conn


@asynccontextmanager
async def anon_tx() -> AsyncIterator[AsyncConnection]:
    """Sahip baglami OLMAYAN islem: yalnizca SECURITY DEFINER fonksiyonlar
    (start_guest, resolve_session, peek_link, submit_quote) icin."""
    pool = await open_pool()
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.owner_id', '', true)")
            yield conn
