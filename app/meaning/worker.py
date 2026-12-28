"""Anlam gorevi (124): surekli calisir, tek kopya yeter.

  python -m app.meaning.worker

Sirayla: yayindaki yeni ya da metni degisen kayitlarin anlamini yazar; suren islerin karsiligini arar (yeni acilan is birkac
saniye icinde, bekleyen is araliklarla: meaning._checked). Site bu goreve baglanmaz: durursa oneriler harf
benzerliginden gelmeye devam eder, yeniden baslayinca kaldigi yerden surer.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from uuid import UUID

from app import actions, catalog, meaning
from app.agent import match
from app.agent.flow import FlowError
from app.db.pool import anon_tx, close_pool, owner_tx
from app.llm.client import BudgetExceeded, get_provider
from app.meaning import model

log = logging.getLogger("n3.meaning")

FILL, JOBS, TOGETHER = 32, 20, 4
IDLE, REFRESH = 3.0, 600.0
RETRY_MIN, FULL_MIN = 10, 360   # model cevap vermedi / gunluk sinir doldu


async def fill(encode, limit: int = FILL) -> int:
    """Anlami yazilmamis kayitlar. Donus: islenen kayit."""
    async with anon_tx() as conn:
        rows = await (await conn.execute("SELECT * FROM core.listing_vectors_due(%s)", (limit,))).fetchall()
    for r in rows:
        vec = await encode(model.LISTING + r["body"])
        async with anon_tx() as conn:
            await conn.execute("SELECT core.listing_vector_set(%s, %s, %s, %s::extensions.halfvec)", (r["id"], r["text_hash"], model.NAME, vec))
    return len(rows)


async def _job(intent_id: UUID, owner_id: UUID, encode) -> None:
    async def need(text: str) -> str:
        return await encode(model.NEED + text)

    async with owner_tx(owner_id) as conn:
        try:
            await meaning.check(conn, owner_id, await match._intent(conn, owner_id, intent_id), need, model.NAME)
        except FlowError:
            await meaning.later(conn, intent_id, FULL_MIN)      # suresi dolmus ya da bu arada kapanmis
        except (meaning.Down, BudgetExceeded) as e:
            log.info("is okunamadi %s: %s", intent_id, e)
            await meaning.later(conn, intent_id, FULL_MIN if isinstance(e, BudgetExceeded) else RETRY_MIN)


async def jobs(encode, limit: int = JOBS) -> int:
    """Karsiligi aranacak isler. Yapay zeka kapaliyken bir sey yapilmaz: aday okunmadan gosterilmez."""
    if get_provider().tier == 0:
        return 0
    async with anon_tx() as conn:
        due = await (await conn.execute("SELECT * FROM core.match_jobs_due(%s)", (limit,))).fetchall()
    gate = asyncio.Semaphore(TOGETHER)

    async def one(d: dict) -> None:
        async with gate:
            try:
                await _job(d["id"], d["owner_id"], encode)
            except Exception:  # noqa: BLE001  bir is otekileri durdurmaz
                log.exception("is eslestirilemedi %s", d["id"])
                _bad[d["id"]] = time.monotonic()

    due = [d for d in due if time.monotonic() - _bad.get(d["id"], -1e9) > RETRY_MIN * 60]
    await asyncio.gather(*(one(d) for d in due))
    return len(due)


_bad: dict[UUID, float] = {}


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    os.nice(10)                      # islemci sikisinca once site cevap verir
    if not model.ready():
        log.error("model dosyasi yok; once: python -m app.meaning.model")
        return 1
    e, lock = model.Encoder(), asyncio.Lock()
    if not model.self_test(e):
        log.error("model bu islemcide yanlis sonuc veriyor, gorev baslamadi")
        return 1

    async def encode(text: str) -> str:
        async with lock:
            return model.literal(await asyncio.to_thread(e.vector, text))

    fresh = -REFRESH
    try:
        async with anon_tx() as conn:
            await conn.execute("SELECT core.listing_vectors_reset(%s)", (model.NAME,))
        log.info("anlam gorevi basladi")
        while True:
            try:
                if time.monotonic() - fresh > REFRESH:
                    async with anon_tx() as conn:
                        await catalog.refresh(conn)
                        await actions.refresh(conn)
                    fresh = time.monotonic()
                n = await jobs(encode) + await fill(encode)
            except Exception:  # noqa: BLE001  veritabani yeniden baslarsa gorev de surer
                log.exception("anlam gorevi bir turu atladi")
                n = 0
                await asyncio.sleep(30)
            if not n:
                await asyncio.sleep(IDLE)
    finally:
        await close_pool()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
