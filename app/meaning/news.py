"""Suren ise sonradan gelen karsilik (129): kisi ariyordu ve yoktu, simdi var. Ana ekranda bir kez gosterilir.

Neyin uydugunu eslestirme gorevi (app/meaning) soyler; burada yalniz isten sonra yayina girenler ayrilir ve hala gecerli
olanlar okunur. Arayana yeni urun ya da firma, sunana yeni talep: ikisi ayni yoldan.
"""
from __future__ import annotations

import logging
from uuid import UUID

from psycopg import AsyncConnection, errors

log = logging.getLogger("n3.meaning")

JOBS, ROWS = 3, 3          # ana ekranda en cok is, is basina gorunen kayit
READ = 200


async def add(conn: AsyncConnection, intent_id: UUID, listings: list[UUID]) -> int:
    if not listings:
        return 0
    try:
        async with conn.transaction():
            return (await (await conn.execute("SELECT core.job_news_add(%s, %s) AS n", (intent_id, listings))).fetchone())["n"]
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):      # 129 calistirilmadi
        return 0


async def fresh(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Gorulmemis haberler, is is. Kapanan is, yayindan kalkan, stogu biten ya da artik uymayan kayit gelmez."""
    from app.agent.find import _in_stock
    from app.agent.jobs import job_title
    from app.agent.match import _CLOSED

    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT w.intent_id, i.constraints, i.goal_summary, n.id, n.name, n.attributes FROM core.job_news w
                     JOIN core.job_matches m ON m.intent_id = w.intent_id AND m.listing_id = w.listing_id AND m.fits
                     JOIN core.intents i ON i.id = w.intent_id AND i.owner_id = w.owner_id
                     JOIN core.nodes n ON n.id = w.listing_id
                    WHERE w.owner_id = %s AND w.seen_at IS NULL AND i.state <> ALL(%s) AND i.ttl_expires_at > now()
                      AND n.status = 'active' AND n.visibility = 'public' AND NOT n.attributes ? 'unlisted'
                      AND (n.attributes ->> 'expires_at')::timestamptz > now()
                    ORDER BY w.created_at DESC, w.listing_id LIMIT %s""", (owner_id, list(_CLOSED), READ))
            rows = await cur.fetchall()
    except (errors.UndefinedTable, errors.InsufficientPrivilege):
        return []
    out: dict[UUID, dict] = {}
    for r in rows:
        a = r["attributes"] or {}
        if (a.get("order") or {}).get("items") and not _in_stock(r):
            continue
        g = out.get(r["intent_id"])
        if g is None:
            if len(out) == JOBS:
                continue
            g = out[r["intent_id"]] = {"intent_id": str(r["intent_id"]), "title": job_title(r["constraints"] or {}, r["goal_summary"]), "total": 0, "items": []}
        g["total"] += 1
        if len(g["items"]) < ROWS:
            price = ((a.get("product") or {}).get("price") or {}).get("value")
            g["items"].append({"listing_id": str(r["id"]), "title": r["name"][:120], **({"price": str(price)[:60]} if price else {}),
                               **({"photo": a["photos"][0]} if a.get("photos") else {})})
    return list(out.values())


async def seen(conn: AsyncConnection, intent_id: UUID) -> int:
    return (await conn.execute("UPDATE core.job_news SET seen_at = now() WHERE intent_id = %s AND owner_id = core.current_owner() AND seen_at IS NULL",
                               (intent_id,))).rowcount


async def feedback_waiting(conn: AsyncConnection) -> int | None:
    """Guven yoneticisine karar bekleyen geri bildirim sayisi; digerlerine None."""
    try:
        async with conn.transaction():
            return (await (await conn.execute("SELECT core.feedback_waiting() AS n")).fetchone())["n"]
    except (errors.UndefinedFunction, errors.UndefinedTable, errors.InsufficientPrivilege):
        return None
