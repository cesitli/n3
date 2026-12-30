"""Sistemin yapamadigi isler (136). Anayasa'nin tek kurali: zararli ya da kanuna aykiri olmayan her seyi yapabilmek icin
sistem kendini gelistirir. Neyin gelistirilecegi buradan bulunur: yapilamayan is, kisisel bilgisi cikarilmis kisa bir adla
yazilir ve kac farkli kisinin yasadigi sayilir. Isaretler ve kararlar sozluktedir (db/seed/gaps.json), kodda yazmaz.

Kayit hicbir zaman sohbeti bozmaz: yazilamazsa gunluge dusulur, akis surer. Ogrenmeye katilmayan hesap sayilmaz.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from itertools import groupby
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection, Error, errors
from pydantic import BaseModel, ConfigDict, Field

from app import actions, catalog, lexicon
from app.db.pool import anon_tx, owner_tx
from app.llm.redact import has_sensitive
from app.places.tr import fold

log = logging.getLogger("n3.gaps")

MAX_LABEL = 120


@lru_cache(maxsize=1)
def book() -> dict:
    d = lexicon.seed_json("gaps.json")
    return {"special": d["special"], "signals": {x["key"]: x for x in d["signals"]}, "statuses": {x["key"]: x for x in d["statuses"]}}


def _again() -> list[str]:
    return [k for k, x in book()["statuses"].items() if x.get("again")]


def _closed() -> list[str]:
    return [k for k, x in book()["statuses"].items() if not x["open"]]


async def note(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, signal: str, text: str | None = None, *,
               sensitive: bool = False) -> bool:
    """Yapilamayan isi yazar. text: isin adi ya da kisinin cumlesi; ad, telefon, adres gibi bilgiler cikarilir."""
    from app.privacy.anonymize import (  # app.privacy akisi ice aktarir: dongu olmasin
        known_names,
        opted_out,
        scrub,
    )

    b = book()
    try:
        async with conn.transaction():
            if await opted_out(conn, owner_id):
                return False
            label = b["signals"][signal].get("name")
            if label is None:
                raw = " ".join((text or "").split())
                if sensitive or has_sensitive(raw):
                    label = b["special"]
                else:
                    label = scrub(raw, await known_names(conn, owner_id)).strip()[:MAX_LABEL].strip()
            key = fold(label)[:MAX_LABEL].strip()
            if len(key) < 2:
                return False
            cur = await conn.execute("SELECT core.gap_add(%s, %s, %s, %s, %s) AS ok", (signal, key, label, intent_id, _again()))
            return bool((await cur.fetchone())["ok"])
    except errors.UndefinedFunction:      # 136 kurulmamis
        return False
    except Error as e:
        log.warning("eksik yazilamadi (%s): %s", signal, e)
        return False


async def expired(limit: int = 1000) -> int:
    """Gece gorevi: suresi sonucsuz dolan isler. Ad isin islemi ve turudur, kisinin yazdigi degil."""
    try:
        async with anon_tx() as conn:
            rows = await (await conn.execute("SELECT * FROM core.gaps_expired('expired', %s)", (limit,))).fetchall()
            await conn.execute("SELECT core.gaps_purge()")
    except errors.UndefinedFunction:
        return 0
    n = 0
    for owner_id, jobs in groupby(rows, key=lambda r: r["owner_id"]):
        async with owner_tx(owner_id) as conn:
            for r in jobs:
                a, t = actions.get(r["kind"]), catalog.get(r["type"]) if r["type"] else None
                name = " · ".join(x.label for x in (a, t) if x)
                n += await note(conn, owner_id, r["intent_id"], "expired", name or "Ne yapılacağı seçilmemiş iş", sensitive=r["sensitive"])
    return n


class GapDecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Annotated[str, Field(max_length=40)]


async def waiting(conn: AsyncConnection) -> dict | None:
    """Yonetim ekrani: karara baglanmamis eksikler, en cok kisinin yasadigi ustte (136 kurulmadiysa None)."""
    b = book()
    try:
        async with conn.transaction():
            rows = await (await conn.execute("SELECT * FROM core.admin_gaps(%s, 50)", (_closed(),))).fetchall()
    except errors.UndefinedFunction:
        return None
    return {"total": rows[0]["total"] if rows else 0,
            "statuses": [{"id": k, "label": x["label"]} for k, x in b["statuses"].items()],
            "items": [{"id": str(r["id"]), "label": r["label"], "why": b["signals"].get(r["signal"], {}).get("label", r["signal"]),
                       "status": r["status"], "status_label": b["statuses"].get(r["status"], {}).get("label"),
                       "people": r["people"], "last_at": r["last_at"].isoformat()} for r in rows]}


async def decide(conn: AsyncConnection, gap_id: UUID, body: GapDecideIn) -> dict:
    from app.agent.flow import FlowError  # flow -> intents -> gaps

    if body.status not in book()["statuses"]:
        raise FlowError("Listeden bir karar seç.", 422)
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.admin_gap_decide(%s, %s)", (gap_id, body.status))
    except errors.UndefinedFunction as e:
        raise FlowError("Bu bölüm henüz kurulmadı.", 503) from e
    except errors.InsufficientPrivilege as e:
        raise FlowError("Bu işlem için yönetici yetkin yok.", 403) from e
    except errors.NoDataFound as e:
        raise FlowError("Bulunamadı.", 404) from e
    return {"ok": True}
