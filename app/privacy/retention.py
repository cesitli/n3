"""Saklama suresi dolan sohbetleri temizleyen gece gorevi (Anayasa 8.6; 034).

  python -m app.privacy.retention          # gunde bir kez (systemd timer / cron)

Sureler ayardadir (N3_LOOSE_CHAT_RETENTION_DAYS, N3_CLOSED_JOB_RETENTION_DAYS, N3_GUEST_GRACE_DAYS).
Her silme o sahibin baglaminda (owner_tx) ve kullanicinin "sil" dedigi yolla yapilir: once anonim ornek,
sonra silme. Suresi dolan isin yalniz sohbeti gider, kaydi durur (089); oturumu bitmis misafirin her seyi gider.
Siparis adresleri teslimden N3_ORDER_ADDRESS_DAYS gun sonra silinir (8.7; 113).
Sonunda bekleyen ornekler yeterince biriktiyse karisik sirayla veri setine gecer.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from itertools import groupby

from psycopg import errors

from app.agent.flow import FlowError
from app.config import get_settings
from app.db.pool import anon_tx, close_pool, owner_tx
from app.privacy import erase_job, erase_loose, erase_talk

log = logging.getLogger("n3.retention")


async def run(limit: int = 500) -> dict:
    s = get_settings()
    async with anon_tx() as conn:
        cur = await conn.execute(
            "SELECT * FROM core.retention_due(make_interval(days => %s), make_interval(days => %s), "
            "make_interval(days => %s), %s)",
            (s.loose_chat_retention_days, s.closed_job_retention_days, s.guest_grace_days, limit))
        due = list(await cur.fetchall())
    stats = {"owners": 0, "talks": 0, "jobs": 0, "loose": 0, "errors": 0}   # talks: is durdu, sohbeti gitti
    cutoff = datetime.now(timezone.utc) - timedelta(days=s.loose_chat_retention_days)
    for owner_id, rows in groupby(due, key=lambda r: r["owner_id"]):
        stats["owners"] += 1
        for r in rows:
            try:
                async with owner_tx(owner_id) as conn:
                    if r["intent_id"] is None:
                        # misafir: ise baglanmamis sohbetin tamami; digerleri: yalniz suresi dolan kismi
                        await erase_loose(conn, owner_id, None if r["reason"] == "guest" else cutoff)
                        stats["loose"] += 1
                    elif r["reason"] == "guest":
                        await erase_job(conn, owner_id, r["intent_id"], system=True)
                        stats["jobs"] += 1
                    else:
                        done = await erase_talk(conn, owner_id, r["intent_id"], system=True)
                        stats["talks" if done["kept"] else "jobs"] += 1
            except FlowError as e:   # tek kaydin hatasi digerlerini durdurmaz
                stats["errors"] += 1
                log.warning("saklama: %s %s: %s", r["reason"], r["intent_id"], e)
    try:
        async with anon_tx() as conn:
            cur = await conn.execute("SELECT core.order_address_purge(%s) AS n", (s.order_address_keep_days,))
            stats["addresses"] = int((await cur.fetchone())["n"])
    except errors.UndefinedFunction:   # 114 kurulmamis
        stats["addresses"] = 0
    try:
        async with anon_tx() as conn:
            cur = await conn.execute("SELECT core.work_room_purge(%s) AS n", (s.closed_job_retention_days,))
            stats["work_talks"] = int((await cur.fetchone())["n"])
    except errors.UndefinedFunction:   # 115 kurulmamis
        stats["work_talks"] = 0
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT core.learning_flush(%s) AS n", (s.learning_batch_min,))
        stats["flushed"] = int((await cur.fetchone())["n"])
    return stats


async def _main() -> None:
    try:
        print(await run())
    finally:
        await close_pool()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_main())
