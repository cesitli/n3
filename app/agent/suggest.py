"""Ana ekran onerileri: suren islere uyan, platformda yayindaki kayitlar (ilan, isletme sayfasi).

Her suren is icin konu benzerligiyle (match.suggestions) birkac kayit secilir; once kullanicidan cevap bekleyen
isler. Kaydin yayindaki kampanyasi (063) varsa etikette yazilir.

Sponsorlu yer (066, app.sponsor; Anayasa 7.4): bir ise konu olarak uyan, bugun suren sponsorlugu olan en cok bir
kayit listenin basina "sponsored": true ve nedeniyle eklenir. Organik liste ayni kalir (ayni kayit iki kez
yazilmaz, sayi siniri organik oneriler icindir); sponsorlu kayit hic yoksa liste yalniz konu benzerligidir.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app import promos, sponsor
from app.agent import match
from app.agent.booking import open_attrs
from app.agent.jobs import CLOSED, job_title

_SKIP_KINDS = ("unknown", "offer_booking")


LOCAL_PER_JOB = 3


async def _jobs(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    cur = await conn.execute(
        """SELECT id, kind, state, goal_summary, constraints, role_edge_id FROM core.intents
            WHERE owner_id = %s AND state <> ALL(%s) AND ttl_expires_at > now() AND kind <> ALL(%s)
            ORDER BY (state = 'awaiting_user') DESC, updated_at DESC LIMIT 4""",
        (owner_id, list(CLOSED), list(_SKIP_KINDS)))
    return await cur.fetchall()


async def local(conn: AsyncConnection, owner_id: UUID, limit: int = 6) -> list[dict]:
    """Suren islere uyan yerel isletmeler (acik veri): platformda kayit azken de oneri bos kalmasin. Yeri bilinen
    isler icin; uye olmadiklari ekranda yazar, siralama koddadir (places.search)."""
    out: list[dict] = []
    seen: set[str] = set()
    for r in await _jobs(conn, owner_id):
        found = await match._local(conn, owner_id, r) or {}
        n = 0
        for x in found.get("items", []):
            if x["node_id"] in seen or n >= LOCAL_PER_JOB or len(out) >= limit:
                continue
            seen.add(x["node_id"])
            n += 1
            out.append({"title": x["name"], "label": x["label"], "where": x["district"] or x["city"],
                        "for": job_title(r["constraints"] or {}, r["goal_summary"]), "for_id": str(r["id"])})
    return out


async def home(conn: AsyncConnection, owner_id: UUID, limit: int = 6) -> list[dict]:
    jobs = await _jobs(conn, owner_id)
    out: list[dict] = []
    seen: set[str] = set()
    paid = await _sponsored(conn, jobs)
    if paid:
        seen.update((paid["listing_id"], " ".join(paid["title"].lower().split())))
    for r in jobs:
        try:
            async with conn.transaction():
                found = await match.suggestions(conn, owner_id, r, limit=4 if paid else 3)   # sponsorlu kayit organikte de cikabilir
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
                return _with(paid, out)
    return _with(paid, out)


def _with(paid: dict | None, out: list[dict]) -> list[dict]:
    return [paid, *out] if paid else out


async def _sponsored(conn: AsyncConnection, jobs: list[dict]) -> dict | None:
    """Islerden birine konu olarak uyan en cok bir sponsorlu kayit (gosterim sayilir)."""
    for r in jobs:
        q = match._topic_of(r)
        terms = [w for w in q.split() if len(w) >= 3][:8] + [q]
        side = match.side_of(r["kind"], ((r["constraints"] or {}).get("matrix") or {}).get("action"))
        found = await sponsor.for_job(conn, q, terms, side, limit=1)
        if not found:
            continue
        s = found[0]
        await sponsor.seen(conn, [str(s["sponsorship_id"])])
        live = await promos.live(conn, s["listing_id"])
        a = s["attributes"] or {}
        return {"listing_id": str(s["listing_id"]), "title": s["name"],
                "for": job_title(r["constraints"] or {}, r["goal_summary"]), "for_id": str(r["id"]),
                "booking": isinstance(open_attrs(a).get("booking"), dict), "match": True,
                "sponsored": True, "sponsorship_id": str(s["sponsorship_id"]), "why": sponsor.REASON,
                **({"promo": promos.describe(live[0])} if live else {})}
    return None
