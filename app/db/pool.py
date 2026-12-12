"""Veritabani havuzu ve sahip-kapsamli islemler.

Kural (Anayasa 2): her istek kendi islemi icinde `SET LOCAL app.owner_id` yapar.
set_config(..., true) islem-yereldir; PgBouncer islem moduyla uyumludur.
Ayar yoksa RLS hicbir satir gostermez (varsayilan-red).
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import get_settings

_pool: AsyncConnectionPool | None = None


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
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


@asynccontextmanager
async def owner_tx(owner_id: UUID | str) -> AsyncIterator[AsyncConnection]:
    """Sahip baglamli islem. Cikista commit, hata olursa rollback."""
    pool = await open_pool()
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.owner_id', %s, true)", (str(owner_id),))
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
