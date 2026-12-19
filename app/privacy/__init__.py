"""Sohbet silme, anonim ogrenme ornegi ve saklama sureleri (Anayasa 8.4, 8.6, 10.1, 16.3; 034).

- erase_job: bir isin sohbetini siler. Acik is once "Vazgectim" sonucuyla kapanir (silme de bir Sonuc'tur).
- erase_all: ise baglanmamis sohbetin tamami ve kapanmis islerin sohbetleri. Acik islere dokunmaz.
- Her silmeden hemen once anonim ornek veri seti kutusuna eklenir (anonymize.harvest); kullanici
  "katilmayayim" dediyse eklenmez. Ornek kullaniciyla iliskilendirilemez, bu yuzden sonradan silinemez.
"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app.agent.flow import FlowError
from app.privacy.anonymize import harvest, opted_out

CLOSED = ("closed", "failed", "expired", "cancelled")


async def available(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT to_regprocedure('core.erase_chat(uuid, timestamptz)') IS NOT NULL AS ok")
    return bool((await cur.fetchone())["ok"])


async def _erase(conn: AsyncConnection, intent_id: UUID | None, before: datetime | None = None) -> int:
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.erase_chat(%s, %s) AS n", (intent_id, before))
            return int((await cur.fetchone())["n"])
    except errors.UndefinedFunction as e:
        raise FlowError("sohbet silme henüz kurulmadı", 503) from e
    except errors.NoDataFound as e:
        raise FlowError("iş bulunamadı", 404) from e
    except errors.ObjectNotInPrerequisiteState as e:
        raise FlowError("iş açık: önce kapatılmalı", 409) from e


async def _expire(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Sistem kapatmasi (saklama suresi): kullanici adina sonuc beyan etmez, isi 'expired' yapar."""
    from app.agent.match import archive_for_intent

    await conn.execute(
        "UPDATE core.intents SET state = 'expired' WHERE id = %s AND owner_id = %s AND state <> ALL(%s)",
        (intent_id, owner_id, list(CLOSED)))
    await archive_for_intent(conn, owner_id, intent_id)


async def erase_job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, system: bool = False) -> dict:
    cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s AND owner_id = %s FOR UPDATE",
                             (intent_id, owner_id))
    intent = await cur.fetchone()
    if not intent:
        raise FlowError("iş bulunamadı", 404)
    if (intent["constraints"] or {}).get("erased"):
        return {"ok": True, "events": 0, "sample": False}
    if not await available(conn):
        raise FlowError("sohbet silme henüz kurulmadı", 503)
    if intent["state"] not in CLOSED and intent["ttl_expires_at"] > datetime.now(intent["ttl_expires_at"].tzinfo):
        if system:
            await _expire(conn, owner_id, intent_id)
        else:
            from app.agent.jobs import close_job

            await close_job(conn, owner_id, intent_id)
        cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id))
        intent = await cur.fetchone()
    sample = await harvest(conn, owner_id, intent)
    n = await _erase(conn, intent_id)
    return {"ok": True, "events": n, "sample": sample}


async def erase_loose(conn: AsyncConnection, owner_id: UUID, before: datetime | None = None) -> int:
    """Ise baglanmamis sohbet (before verilirse ondan eskisi)."""
    await harvest(conn, owner_id, None, before=before)
    return await _erase(conn, None, before)


async def erase_all(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Tum sohbet gecmisi: ise baglanmamis sohbet + kapanmis isler. Acik isler kalir (sayisi doner)."""
    if not await available(conn):
        raise FlowError("sohbet silme henüz kurulmadı", 503)
    n = await erase_loose(conn, owner_id)
    cur = await conn.execute(
        """SELECT id FROM core.intents
            WHERE owner_id = %s AND NOT coalesce((constraints ->> 'erased')::boolean, false)
              AND (state = ANY(%s) OR ttl_expires_at <= now())""", (owner_id, list(CLOSED)))
    jobs = [r["id"] for r in await cur.fetchall()]
    for iid in jobs:
        n += (await erase_job(conn, owner_id, iid))["events"]
    cur = await conn.execute(
        """SELECT count(*) AS n FROM core.intents
            WHERE owner_id = %s AND state <> ALL(%s) AND ttl_expires_at > now()""", (owner_id, list(CLOSED)))
    return {"ok": True, "jobs": len(jobs), "events": n, "open_left": int((await cur.fetchone())["n"])}


async def set_contribution(conn: AsyncConnection, owner_id: UUID, contribute: bool) -> None:
    """Veri setine katki (varsayilan acik). Kapatilirsa bundan sonraki silmelerde ornek alinmaz."""
    await conn.execute(
        "UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s AND owner_id = %s",
        (Jsonb({"dataset_opt_out": not contribute}), owner_id, owner_id))
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,'user','app','inbound','dataset_preference',%s)""",
        (owner_id, Jsonb({"contribute": contribute})))


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Panelim: veri seti tercihi ve saklama sureleri."""
    from app.config import get_settings

    s = get_settings()
    cur = await conn.execute(
        """SELECT count(*) FILTER (WHERE state <> ALL(%(c)s) AND ttl_expires_at > now()) AS open,
                  count(*) FILTER (WHERE (state = ANY(%(c)s) OR ttl_expires_at <= now())
                                     AND NOT coalesce((constraints ->> 'erased')::boolean, false)) AS closed
             FROM core.intents WHERE owner_id = %(me)s""", {"c": list(CLOSED), "me": owner_id})
    r = await cur.fetchone()
    return {"contribute": not await opted_out(conn, owner_id), "open": int(r["open"]), "closed": int(r["closed"]),
            "loose_days": s.loose_chat_retention_days, "closed_days": s.closed_job_retention_days,
            "guest_days": s.guest_grace_days, "available": await available(conn)}
