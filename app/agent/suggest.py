"""Ana ekran onerileri: suren islere uyan, platformda yayindaki kayitlar (ilan, isletme sayfasi).

Her suren is icin konu benzerligiyle (match.suggestions) birkac kayit secilir; once kullanicidan cevap bekleyen
isler. Kaydin yayindaki kampanyasi (063) varsa etikette yazilir. Para karsiligi one cikarma (sponsorlu yer)
henuz yoktur: hicbir oneri "sponsorlu" diye isaretlenmez, sira yalniz konu benzerligidir.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app import promos
from app.agent import match
from app.agent.jobs import CLOSED, job_title

_SKIP_KINDS = ("unknown", "offer_booking")


async def home(conn: AsyncConnection, owner_id: UUID, limit: int = 6) -> list[dict]:
    cur = await conn.execute(
        """SELECT id, kind, state, goal_summary, constraints FROM core.intents
            WHERE owner_id = %s AND state <> ALL(%s) AND ttl_expires_at > now() AND kind <> ALL(%s)
            ORDER BY (state = 'awaiting_user') DESC, updated_at DESC LIMIT 4""",
        (owner_id, list(CLOSED), list(_SKIP_KINDS)))
    jobs = await cur.fetchall()
    out: list[dict] = []
    seen: set[str] = set()
    for r in jobs:
        try:
            async with conn.transaction():
                found = await match.suggestions(conn, owner_id, r, limit=3)
        except Exception:  # noqa: BLE001  oneri istege bagli; bir isin aramasi digerlerini durdurmaz
            found = []
        title = job_title(r["constraints"] or {}, r["goal_summary"])
        for s in found:
            name = " ".join(str(s["title"]).lower().split())
            if s["listing_id"] in seen or name in seen:   # ayni adli iki kayit (kopya ilan) bir kez
                continue
            seen.update((s["listing_id"], name))
            live = await promos.live(conn, s["listing_id"])   # yalniz su an gecerli kampanyalar
            out.append({"listing_id": s["listing_id"], "title": s["title"], "for": title,
                        "for_id": str(r["id"]), "booking": s.get("booking", False),
                        "match": s.get("match", False),
                        **({"promo": promos.describe(live[0])} if live else {})})
            if len(out) >= limit:
                return out
    return out
