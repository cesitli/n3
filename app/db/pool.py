"""Veritabani havuzu ve sahip-kapsamli islemler.

Kural: her istek kendi islemi icinde `SET LOCAL app.owner_id` yapar.
set_config(..., true) islem-yereldir; PgBouncer islem moduyla uyumludur.
Ayar yoksa RLS hicbir satir gostermez (varsayilan-red).

Model cagrisi sirasinda baglanti birakilir (`detached`): o ana kadarki is kaydedilir, baglanti havuza doner,
cagri bitince yeni bir baglantiyla ayni sahip baglaminda yeni bir islem acilir. Boylece saniyeler suren bir model
cagrisi havuzdaki bir baglantiyi ve acik bir islemi tutmaz (kapasite raporu, 2026-12). Cagridan once kilitlenen
satirlar (`watch`) cagridan sonra yeniden kilitlenir; arada baska bir istek degistirdiyse `ConcurrentChange`
(HTTP 409) atilir, eski kopyanin uzerine yazilmaz.
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Awaitable, Callable, TypeVar
from uuid import UUID

from psycopg import AsyncConnection, errors, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import get_settings

T = TypeVar("T")

_pool: AsyncConnectionPool | None = None
_pay_pool: AsyncConnectionPool | None = None

# Kurum adina calisirken isi yapan kisi (039). Istek basinda oturumdan kurulur; kisinin kendi kapsamindaki
# islemlerde (owner_id == kisi) yazilmaz, boylece kisi kendi adina calisir.
_ACTOR: ContextVar[UUID | None] = ContextVar("n3_actor", default=None)


def set_actor(actor_id: UUID | None) -> None:
    _ACTOR.set(actor_id)


# Kaynak dokunusu (056): ziyaretci izin verdiyse imzali kaynak cerezinden okunan JSON. Istek basinda kurulur ve
# her islemde `app.touch` olarak verilir; cekirdek yalniz musterinin kendi oturumunda acilan kayitta kullanir.
_TOUCH: ContextVar[str | None] = ContextVar("n3_touch", default=None)


def set_touch(touch_json: str | None) -> None:
    _TOUCH.set(touch_json)


# Islem ucreti onayi (150): kisi tutari gorup kabul ettiyse bu istekte ayrilabilecek en cok kurus. Cekirdek her pay icin dusurur.
_SHARE: ContextVar[int] = ContextVar("n3_share", default=0)


def set_share(kurus: int) -> None:
    _SHARE.set(kurus)


class ShareNeeded(Exception):
    """Bu adimdan once isletmenin islem ucreti ayrilmali (150, N3S01). mine: karari hesabin sahibi mi veriyor; have: kredisi."""

    def __init__(self, kurus: int, mine: bool, have: int | None):
        super().__init__("islem ucreti onayi gerekiyor")
        self.kurus, self.mine, self.have = kurus, mine, have

    @classmethod
    def of(cls, e: BaseException) -> "ShareNeeded | None":
        if isinstance(e, cls):
            return e
        if getattr(e, "sqlstate", None) != "N3S01":
            return None
        d = json.loads(e.diag.message_detail)      # type: ignore[attr-defined]
        return cls(d["kurus"], d["mine"], d.get("have"))


class ConcurrentChange(Exception):
    """Model cagrisi sirasinda (baglanti birakilmisken) kilitli bir satiri baska bir istek degistirdi."""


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


class ScopedConn:
    """Sahip baglamli islemin baglantisi. Disaridan bir AsyncConnection gibi kullanilir (execute, transaction ...);
    model cagrisi icin `detached` baglantiyi gecici olarak havuza geri verir."""

    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool
        self._conn: AsyncConnection | None = None
        self._depth = 0                      # acik ic islem (savepoint) sayisi
        self._watch: list[tuple[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        if self._conn is None:
            raise RuntimeError("baglanti model cagrisi sirasinda kullanilamaz")
        return getattr(self._conn, name)

    async def _acquire(self, owner: str, actor: str | None) -> None:
        self._conn = await self._pool.getconn()
        try:
            await self._conn.execute("SELECT set_config('app.owner_id', %s, true)", (owner,))
            if actor:
                await self._conn.execute("SELECT set_config('app.actor_id', %s, true)", (actor,))
            # kaynak dokunusu (056): baglanti model cagrisindan sonra yeniden alininca da kurulur
            if touch := _TOUCH.get():
                await self._conn.execute("SELECT set_config('app.touch', %s, true)", (touch,))
            if share := _SHARE.get():
                await self._conn.execute("SELECT set_config('app.share_ok', %s, true)", (str(share),))
        except BaseException:
            await self._release(commit=False)
            raise

    async def _release(self, *, commit: bool) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            if commit:
                await conn.commit()
            else:
                await conn.rollback()
        finally:
            await self._pool.putconn(conn)

    @asynccontextmanager
    async def transaction(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        """Ic islem (savepoint). Icindeyken baglanti birakilmaz."""
        self._depth += 1
        try:
            async with self._conn.transaction(*args, **kwargs) as tx:   # type: ignore[union-attr]
                yield tx
        finally:
            self._depth -= 1

    def watch(self, table: str, row_id: Any) -> None:
        """Bu satir FOR UPDATE ile kilitlendi: baglanti birakilip geri alininca yeniden kilitlenir ve denetlenir."""
        key = (table, row_id)
        if key not in self._watch:
            self._watch.append(key)

    async def _versions(self, *, lock: bool) -> dict[tuple[str, Any], str | None]:
        out: dict[tuple[str, Any], str | None] = {}
        for table, rid in self._watch:
            q = sql.SQL("SELECT xmin::text AS v FROM core.{} WHERE id = %s" + (" FOR UPDATE" if lock else ""))
            cur = await self._conn.execute(q.format(sql.Identifier(table)), (rid,))   # type: ignore[union-attr]
            row = await cur.fetchone()
            out[(table, rid)] = row["v"] if row else None
        return out

    async def detached(self, fn: Callable[[], Awaitable[T]]) -> T:
        """fn'i baglanti havuzdayken calistirir. Ic islem (savepoint) aciksa baglanti tutulur (eski davranis)."""
        if self._depth > 0 or self._conn is None:
            return await fn()
        cur = await self._conn.execute(
            "SELECT current_setting('app.owner_id', true) AS o, current_setting('app.actor_id', true) AS a")
        g = await cur.fetchone()
        before = await self._versions(lock=False)
        await self._release(commit=True)
        try:
            result = await fn()
        finally:
            await self._acquire(g["o"] or "", g["a"] or None)
        if before and await self._versions(lock=True) != before:
            raise ConcurrentChange("bu iş az önce başka bir istekle güncellendi")
        return result


async def detached(conn: Any, fn: Callable[[], Awaitable[T]]) -> T:
    """Uzun suren dis cagri (model) icin baglantiyi birak. Duz AsyncConnection'da (betikler, testler) tutar."""
    if isinstance(conn, ScopedConn):
        return await conn.detached(fn)
    return await fn()


async def rows_by(conn: Any, fast: str, slow: str, args: dict) -> list[dict]:
    """fast: veritabanindaki hazir islevle (satir guvenligi altinda indeks kullanamayan aramalar; 123). Islev henuz
    kurulmamissa ayni sonucu veren slow sorgusu calisir."""
    try:
        async with conn.transaction():
            return await (await conn.execute(fast, args)).fetchall()
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return await (await conn.execute(slow, args)).fetchall()


def watch(conn: Any, table: str, row_id: Any) -> None:
    """FOR UPDATE ile kilitlenen satiri izlemeye al (bkz. ScopedConn.detached)."""
    if isinstance(conn, ScopedConn):
        conn.watch(table, row_id)


@asynccontextmanager
async def _scoped(owner: str, actor: str | None) -> AsyncIterator[ScopedConn]:
    sc = ScopedConn(await open_pool())
    await sc._acquire(owner, actor)
    try:
        yield sc
    except BaseException as e:
        await sc._release(commit=False)
        if need := ShareNeeded.of(e):
            raise need from e
        raise
    await sc._release(commit=True)


@asynccontextmanager
async def owner_tx(owner_id: UUID | str) -> AsyncIterator[ScopedConn]:
    """Sahip baglamli islem. Cikista commit, hata olursa rollback."""
    actor = _ACTOR.get()
    async with _scoped(str(owner_id), str(actor) if actor is not None and str(actor) != str(owner_id) else None) as c:
        yield c


@asynccontextmanager
async def anon_tx() -> AsyncIterator[ScopedConn]:
    """Sahip baglami OLMAYAN islem: yalnizca SECURITY DEFINER fonksiyonlar
    (start_guest, resolve_session, peek_link, submit_quote) icin."""
    async with _scoped("", None) as c:
        yield c
