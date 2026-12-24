"""Ana ekran onerileri: suren islere uyan, platformda yayindaki kayitlar (ilan, isletme sayfasi).

Her suren is icin konu benzerligiyle (match.suggestions) birkac kayit ve rehberden yakin isletme secilir; once
kullanicidan cevap bekleyen isler. Kaydin yayindaki kampanyasi (063) varsa etikette yazilir.

Sponsorlu yer (066, app.sponsor; Anayasa 7.4): bir ise konu olarak uyan, bugun suren sponsorlugu olan en cok bir
kayit listenin basina "sponsored": true ve nedeniyle eklenir. Organik liste ayni kalir (ayni kayit iki kez
yazilmaz, sayi siniri organik oneriler icindir); sponsorlu kayit hic yoksa liste yalniz konu benzerligidir.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app import actions, catalog, promos, sponsor
from app.agent import match, typeplaces
from app.agent.booking import open_attrs
from app.agent.jobs import _ARCHIVED, CLOSED, _draft_params, job_title, undecided

MAX_JOBS = 20     # oneri aranan suren is
MAX_CARDS = 12    # sponsorlu haric
PER_JOB = 3       # her kaynaktan (yayindaki kayit, rehber): biri digerinin yerini almaz
MAX_ASK = 2       # bir istekte isletme kategorisi modele sectirilen tur (tur basina bir kez; agent/typeplaces.py)


async def _jobs(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Konusu belli suren islerin hepsi (plan ve belge isleri de: uyan yayindaki kayit onlara da gosterilir).
    Arsiv'dekiler (uzun suredir dokunulmayan taslak) en sonda: onerileri kaybolmaz, suren islerin yerini almaz."""
    cur = await conn.execute(
        f"""SELECT i.id, i.kind, i.state, i.goal_summary, i.constraints, i.role_edge_id,
                    {_ARCHIVED} AS archived FROM core.intents i
             WHERE i.owner_id = %(me)s AND i.state <> ALL(%(closed)s) AND i.ttl_expires_at > now()
             ORDER BY archived, (i.state = 'awaiting_user') DESC, i.updated_at DESC LIMIT 60""",
        {"me": owner_id, "closed": list(CLOSED), **_draft_params()})
    out = []
    for r in await cur.fetchall():
        kind = (r["constraints"] or {}).get("route") or r["kind"]
        if not undecided(kind) and not actions.is_setup(kind):
            out.append(r)
    return out[:MAX_JOBS]


async def _for_job(conn: AsyncConnection, owner_id: UUID, r: dict, ask: bool) -> tuple[list[dict], bool]:
    """Bir isin adaylari: once yayindaki kayitlar, sonra rehberdeki isletmeler (uye olmadiklari ekranda yazar;
    siralama places.search'te). Ikinci deger: isletme aramak icin isin yeri eksik mi."""
    try:
        async with conn.transaction():
            found = await match.suggestions(conn, owner_id, r, limit=PER_JOB + 1)   # biri sponsorlu ya da kopya cikabilir
    except Exception:  # noqa: BLE001  oneri istege bagli; bir isin aramasi digerlerini durdurmaz
        found = []
    near = await match._local(conn, owner_id, r, ask=ask) or {}
    return ([{"listing_id": s["listing_id"], "title": s["title"], "booking": s.get("booking", False),
              "match": s.get("match", False)} for s in found]
            + [{"node_id": x["node_id"], "title": x["name"], "label": x["label"], "where": x["district"] or x["city"]}
               for x in near.get("items", [])]), bool(near.get("needs_place"))


async def home(conn: AsyncConnection, owner_id: UUID, limit: int = MAX_CARDS) -> dict:
    """Butun suren islerin onerileri. Yer sirayla dagitilir: her isten birer kart, sonra ikinciler; tek is listeyi
    doldurmaz. items: yayindaki kayitlar, local: rehberdeki isletmeler (n: ortak sira), waiting: onerisi cikmayan isler."""
    jobs = await _jobs(conn, owner_id)
    paid = await _sponsored(conn, jobs)
    seen: set[str] = set()
    if paid:
        seen.update((paid["listing_id"], _name(paid["title"])))
    queues, waiting = [], []
    asked: set[str] = set()
    for r in jobs:
        t = await catalog.fetch(conn, (r["constraints"] or {}).get("type"))
        if t and typeplaces.missing(t) and len(asked) < MAX_ASK:
            asked.add(t.key)
        rows, needs_place = await _for_job(conn, owner_id, r, ask=t is not None and t.key in asked)
        head = {"for": job_title(r["constraints"] or {}, r["goal_summary"]), "for_id": str(r["id"])}
        if rows:
            queues.append((r["archived"], head, rows, {True: 0, False: 0}))
        elif match.searchable(r) and not r["archived"]:
            waiting.append({**head, **({"needs_place": True} if needs_place else {})})
    items, near, n = [], [], 0
    # once suren isler, sonra Arsiv'dekiler; her turda her isten birer kart
    for head, rows, got in [q[1:] for old in (False, True) for _ in range(2 * PER_JOB) for q in queues if q[0] is old]:
        x = next((x for x in rows if got["listing_id" in x] < PER_JOB
                  and not {x.get("listing_id") or x["node_id"], _name(x["title"])} & seen), None)   # kopya bir kez
        if x is None or n >= limit:
            continue
        got["listing_id" in x] += 1
        seen.update((x.get("listing_id") or x["node_id"], _name(x["title"])))
        if "listing_id" in x:
            live = await promos.live(conn, x["listing_id"])   # yalniz su an gecerli kampanyalar
            items.append({**x, **head, "n": n, **({"promo": promos.describe(live[0])} if live else {})})
        else:
            near.append({**{k: v for k, v in x.items() if k != "node_id"}, **head, "n": n})
        n += 1
    return {"items": [paid, *items] if paid else items, **({"local": near} if near else {}),
            **({"waiting": waiting} if waiting else {})}


def _name(title: str) -> str:
    return " ".join(str(title).lower().split())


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
