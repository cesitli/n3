"""Ana ekran onerileri: suren islere uyan, platformda yayindaki kayitlar (ilan, isletme sayfasi).

Her suren is icin konu benzerligiyle (match.suggestions) birkac kayit ve rehberden yakin isletme secilir; once
kullanicidan cevap bekleyen isler. Kaydin yayindaki kampanyasi (063) varsa etikette yazilir.

Iki gorunum vardir: items/local butun islerden karisik (her isten birer kart), groups is basina GROUP kayit.

Sponsorlu yer (066, app.sponsor; Anayasa 7.4): ise konu olarak uyan, bugun suren sponsorlugu olan en cok uc kayit
listenin basina "sponsored": true ve nedeniyle eklenir. Organik siralama ayni kalir (ayni kayit iki kez yazilmaz);
sponsorlu kayit yoksa ya da azsa yeri organik onerilere kalir, bos yer sponsorlu diye doldurulmaz.
"""
from __future__ import annotations

from itertools import zip_longest
from uuid import UUID

from psycopg import AsyncConnection

from app import actions, catalog, promos, sponsor
from app.agent import match, typeplaces
from app.agent.jobs import _ARCHIVED, CLOSED, _draft_params, job_title, undecided

MAX_JOBS = 20     # oneri aranan suren is
MAX_CARDS = 12    # sponsorlu haric
PER_JOB = 3       # her kaynaktan (yayindaki kayit, rehber): biri digerinin yerini almaz
MAX_ASK = 2       # bir istekte isletme kategorisi modele sectirilen tur (tur basina bir kez; agent/typeplaces.py)
GROUP = 6         # is basina gosterilen kayit: en cok sponsor.PER_LIST'i sponsorlu


async def _jobs(conn: AsyncConnection, owner_id: UUID, role: str | None = None) -> list[dict]:
    """Suren islerin hepsi (plan ve belge isleri de: uyan yayindaki kayit onlara da gosterilir).
    Arsiv'dekiler (uzun suredir dokunulmayan taslak) en sonda: onerileri kaybolmaz, suren islerin yerini almaz.
    role: yalniz o rolun isleri (sol kenarda secili rol; roller birbirini gormez, 2.3)."""
    cur = await conn.execute(
        f"""SELECT i.id, i.kind, i.state, i.goal_summary, i.constraints, i.role_edge_id, r.name AS role_name,
                    r.attributes ->> 'label' AS role_label, coalesce((r.attributes ->> 'sensitive')::boolean, false) AS role_sensitive,
                    {_ARCHIVED} AS archived FROM core.intents i
             LEFT JOIN core.edges e ON e.id = i.role_edge_id AND e.owner_id = i.owner_id
             LEFT JOIN core.nodes r ON r.id = e.target_id
             WHERE i.owner_id = %(me)s AND i.state <> ALL(%(closed)s) AND i.ttl_expires_at > now()
               AND (%(role)s::text IS NULL OR coalesce(r.name, 'personal') = %(role)s)
             ORDER BY archived, (i.state = 'awaiting_user') DESC, i.updated_at DESC LIMIT 60""",
        {"me": owner_id, "closed": list(CLOSED), "role": role, **_draft_params()})
    return [r for r in await cur.fetchall() if not actions.is_catalog(r["kind"])]      # toplu urun yukleme bir arayis degildir: karsiligi aranmaz


async def _for_job(conn: AsyncConnection, owner_id: UUID, r: dict, ask: bool) -> tuple[list[dict], dict]:
    """Bir isin adaylari: once yayindaki kayitlar, sonra rehberdeki isletmeler (uye olmadiklari ekranda yazar;
    siralama places.search'te). Ikinci deger: isletme aramak icin eksik olan (isin yeri, modelin cevabi, isin konusu)."""
    if undecided((r["constraints"] or {}).get("route") or r["kind"]) and not match.searchable(r):
        return [], {"unclear": True}
    try:
        async with conn.transaction():
            found = await match.suggestions(conn, owner_id, r, limit=GROUP + 1)   # biri sponsorlu ya da kopya cikabilir
    except Exception:  # noqa: BLE001  oneri istege bagli; bir isin aramasi digerlerini durdurmaz
        found = []
    near, pending = await match.near(conn, owner_id, r, ask=ask)
    near = near or {}
    return ([{"listing_id": s["listing_id"], "title": s["title"], "booking": s.get("booking", False), "match": s.get("match", False),
              "side": s.get("side"), **({"photo": s["photo"]} if s.get("photo") else {})} for s in found]
            + [{"node_id": x["node_id"], "title": x["name"], "label": x["label"], "where": x["district"] or x["city"],
                **({"km": x["km"], "where": x["city"]} if x.get("km") else {})} for x in near.get("items", [])],
            {**({"needs_place": True} if near.get("needs_place") else {}), **({"pending": True} if pending else {})})


def _id(x: dict) -> str:
    return x.get("listing_id") or x["node_id"]


def _group(paid: list[dict], rows: list[dict]) -> list[dict]:
    """Is basina GROUP kayit: basta sponsorlular, sonra bir yayindaki kayit bir isletme; bos kalan yeri oburu doldurur."""
    seen = {k for x in paid for k in (x["listing_id"], _name(x["title"]))}
    left = []
    for x in rows:
        if not {_id(x), _name(x["title"])} & seen:
            seen.update((_id(x), _name(x["title"])))
            left.append(x)
    ours, near = [x for x in left if "listing_id" in x], [x for x in left if "node_id" in x]
    mixed = [x for pair in zip_longest(ours, near) for x in pair if x]
    return [*paid, *mixed][:GROUP]


async def _with_promo(conn: AsyncConnection, x: dict) -> dict:
    live = await promos.live(conn, x["listing_id"]) if "listing_id" in x and "promo" not in x else None   # yalniz su an gecerli
    return {**x, "promo": promos.describe(live[0])} if live else x


async def _view(conn: AsyncConnection, r: dict, paid: list[dict], rows: list[dict], state: dict) -> dict:
    return {**_head(r), **state, "setup": actions.is_setup((r["constraints"] or {}).get("route") or r["kind"]),
            "items": [await _with_promo(conn, x) for x in _group(paid, rows)]}


def _head(r: dict) -> dict:
    return {"for": job_title(r["constraints"] or {}, r["goal_summary"]), "for_id": str(r["id"])}


async def one(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict | None:
    """Tek isin grubu; karsi tarafi henuz sorulmadiysa simdi sorulur (ana ekran beklemez, sonra bununla doldurur)."""
    r = next((r for r in await _jobs(conn, owner_id) if r["id"] == intent_id), None)
    if r is None:
        return None
    rows, state = await _for_job(conn, owner_id, r, ask=True)
    return await _view(conn, r, await match.sponsored(conn, r), rows, state)


async def home(conn: AsyncConnection, owner_id: UUID, limit: int = MAX_CARDS, role: str | None = None) -> dict:
    """Suren islerin onerileri (role verilirse yalniz o rolunkiler). groups: is basina kayitlar. Karisik gorunumde yer sirayla dagitilir: her isten birer
    kart, sonra ikinciler; tek is listeyi doldurmaz. items: yayindaki kayitlar, local: rehberdeki isletmeler (n: ortak
    sira), waiting: onerisi cikmayan isler (pending: karsi tarafi henuz soruluyor)."""
    jobs = (await _jobs(conn, owner_id, role))[:MAX_JOBS]
    ads = {r["id"]: await match.sponsored(conn, r) for r in jobs}
    paid = _paid_mix([(_head(r), ads[r["id"]]) for r in jobs])
    await sponsor.seen(conn, [x["sponsorship_id"] for x in paid])   # karisik gorunum acilista ekranda; digerleri gorununce sayilir
    seen = {k for x in paid for k in (x["listing_id"], _name(x["title"]))}
    queues, waiting, groups = [], [], []
    asked: set[str] = set()
    for r in jobs:
        t = await catalog.fetch(conn, (r["constraints"] or {}).get("type"))
        if t and typeplaces.missing(t) and len(asked) < MAX_ASK:
            asked.add(t.key)
        rows, state = await _for_job(conn, owner_id, r, ask=False)
        if not state and not any("node_id" in x for x in rows) and t is not None and t.key in asked:
            rows, state = await _for_job(conn, owner_id, r, ask=True)
        groups.append(await _view(conn, r, ads[r["id"]], rows, state))
        if rows:
            queues.append((r["archived"], _head(r), rows, {True: 0, False: 0}))
        elif match.searchable(r) and not r["archived"]:
            waiting.append({**_head(r), **state})
    lead = {x["for_id"] for x in paid}          # karisik gorunumde sponsorlusu ustte duran is, ilk turda sona gecer
    queues.sort(key=lambda q: q[1]["for_id"] in lead)
    items, near, n = [], [], 0
    # once suren isler, sonra Arsiv'dekiler; her turda her isten birer kart
    for head, rows, got in [q[1:] for old in (False, True) for _ in range(2 * PER_JOB) for q in queues if q[0] is old]:
        x = next((x for x in rows if got["listing_id" in x] < PER_JOB
                  and not {_id(x), _name(x["title"])} & seen), None)   # kopya bir kez
        if x is None or n >= limit:
            continue
        got["listing_id" in x] += 1
        seen.update((_id(x), _name(x["title"])))
        if "listing_id" in x:
            items.append({**await _with_promo(conn, x), **head, "n": n})
        else:
            near.append({**x, **head, "n": n})
        n += 1
    return {"items": [*paid, *items], **({"local": near} if near else {}), **({"waiting": waiting} if waiting else {}),
            **({"groups": groups} if groups else {})}


def _name(title: str) -> str:
    return " ".join(str(title).lower().split())


def _paid_mix(jobs: list[tuple[dict, list[dict]]]) -> list[dict]:
    """Karisik gorunumun basindaki sponsorlular: once her isten birer, en cok PER_LIST; ayni kayit bir kez."""
    out: dict[str, dict] = {}
    for turn in zip_longest(*[[{**x, **head} for x in ads] for head, ads in jobs]):
        for x in turn:
            if x and x["listing_id"] not in out and len(out) < sponsor.PER_LIST:
                out[x["listing_id"]] = x
    return list(out.values())
