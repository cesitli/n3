"""Saklama suresi dolan sohbetleri temizleyen gece gorevi (KVKK; 034).

  python -m app.privacy.retention          # gunde bir kez (systemd timer / cron)

Sureler ayardadir (N3_LOOSE_CHAT_RETENTION_DAYS, N3_CLOSED_JOB_RETENTION_DAYS, N3_GUEST_GRACE_DAYS).
Once biten islerin ve durmus sohbetlerin kisisel bilgisiz ornegi alinir (126); ogrenme silinmeyi beklemez.
Her silme o sahibin baglaminda (owner_tx) ve kullanicinin "sil" dedigi yolla yapilir: ornegi alinmadiysa once ornek,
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

from app import gaps
from app.agent.flow import FlowError
from app.config import get_settings
from app.db.pool import anon_tx, close_pool, owner_tx
from app.privacy import erase_job, erase_loose, erase_talk
from app.privacy.anonymize import learn

log = logging.getLogger("n3.retention")

LEARN_NOTICE = 5      # sohbetin beklemeden ogrenmede kullanildigini yazan aydinlatma metni (chat.js NOTICE_VERSION)


async def learn_all(limit: int) -> int:
    """Kisisel bilgisi cikarilmis ornekler (126): kayitlar yerinde durur, ornek kimseye baglanmaz."""
    try:
        async with anon_tx() as conn:
            due = list(await (await conn.execute("SELECT * FROM core.learn_due(%s, %s)", (LEARN_NOTICE, limit))).fetchall())
    except errors.UndefinedFunction:   # 126 kurulmamis
        return 0
    n = 0
    for r in due:
        try:
            async with owner_tx(r["owner_id"]) as conn:
                n += await learn(conn, r["owner_id"], r["intent_id"])
        except Exception:   # noqa: BLE001  tek kaydin hatasi digerlerini durdurmaz; metin kayda yazilmaz
            log.warning("ogrenme ornegi alinamadi: is %s", r["intent_id"])
    return n


async def run(limit: int = 500) -> dict:
    s = get_settings()
    learned = await learn_all(5000) if s.learn_now else 0
    async with anon_tx() as conn:
        cur = await conn.execute(
            "SELECT * FROM core.retention_due(make_interval(days => %s), make_interval(days => %s), "
            "make_interval(days => %s), %s)",
            (s.loose_chat_retention_days, s.closed_job_retention_days, s.guest_grace_days, limit))
        due = list(await cur.fetchall())
    stats = {"owners": 0, "talks": 0, "jobs": 0, "loose": 0, "errors": 0, "learned": learned}   # talks: is durdu, sohbeti gitti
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
    try:
        async with anon_tx() as conn:
            cur = await conn.execute("SELECT core.feedback_shots_purge() AS n")
            stats["feedback_shots"] = int((await cur.fetchone())["n"])
    except errors.UndefinedFunction:   # 128 kurulmamis
        stats["feedback_shots"] = 0
    stats["gaps"] = await gaps.expired()       # suresi sonucsuz dolan isler gelistirilecekler listesine (136)
    stats["gap_fixes"] = await gaps.nightly()  # gunun eksikleri: neden ve cozum onerisi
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
