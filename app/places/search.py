"""Talebe gore yerel isletme arama (yalniz okur, RLS altinda: yalniz herkese acik dugumler).

Akis: talep metni -> is turu (trades) -> il/ilce (kullanicinin sectigi ya da metinden) ->
core.nodes'ta o il/ilcedeki Overture isletmeleri. Ilcede az sonuc varsa il geneline genisler.
Siralama koddadir; model isletme secmez, puanlamaz. Dis guven puani gosterilmez (Anayasa 13.1).
"""
from __future__ import annotations

import time
from dataclasses import replace
from uuid import UUID

from psycopg import AsyncConnection, errors

from app.catalog import current as catalog
from app.catalog import fetch as fetch_type
from app.catalog import local_trade
from app.db.pool import rows_by
from app.places.tr import IL, IL_BY_FOLD, fold
from app.places.trades import Trade, by_key, name_has, stem_regex, trade_for

ATTRIBUTION = "Kaynak: Overture Maps Foundation (açık veri)"
FOUND_MAX = 500     # bir yerde siralanan en cok isletme (en uygunlari, 123)
HIDDEN_ROOM = 5      # sahibi gizlemis satirlarin yerine siradakiler gelsin
MIN_LOCAL = 3        # ilcede bundan az aday varsa il geneline genisle
LIMIT = 10           # is ekraninda gosterilen kayit (sponsorlular dahil toplam 10; app/agent/match.py)


# Bitisik yazilan ek (kesme isaretiyle yazilan ek zaten ayri sozcuk olur): Termede, Bafradan, Rizeli.
_SUFFIX = {"da", "de", "ta", "te", "dan", "den", "tan", "ten", "daki", "deki", "taki", "teki", "ya", "ye", "a", "e",
           "li", "lu", "nin", "nun", "in", "un"}

_AREAS: tuple[float, list[dict]] | None = None
_AREAS_TTL = 600.0
_CATS: tuple[float, list[str], list[str]] | None = None
MIN_CATEGORY = 5     # rehberde bundan az isletmesi olan kategori modele sunulmaz
COMMON = 2000        # bundan azi "seyrek": cogu ilcede yoktur (il basina ~25)


async def areas(conn: AsyncConnection) -> list[dict]:
    """il/ilce/isletme sayisi (core.place_areas). 004 yuklu degilse bos liste."""
    global _AREAS
    if _AREAS and time.monotonic() - _AREAS[0] < _AREAS_TTL:
        return _AREAS[1]
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT city, district, n FROM core.place_areas")
            rows = [dict(r) for r in await cur.fetchall()]
    except (errors.UndefinedTable, errors.InsufficientPrivilege):
        rows = []
    if rows:   # bos liste saklanmaz: rehber ilk kez yuklenince oneriler yeniden baslatmadan gelir
        _AREAS = (time.monotonic(), rows)
    return rows


async def categories(conn: AsyncConnection) -> list[str]:
    """Rehberde gercekten bulunan isletme kategorileri, cok olandan aza (core.place_categories, 100). Yoksa bos liste."""
    global _CATS
    if _CATS and time.monotonic() - _CATS[0] < _AREAS_TTL:
        return _CATS[1]
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT key, n FROM core.place_categories WHERE n >= %s ORDER BY n DESC, key", (MIN_CATEGORY,))
            rows = await cur.fetchall()
    except errors.Error:   # 100 yuklu degil ya da gorunum henuz doldurulmadi
        rows = []
    keys = [r["key"] for r in rows]
    if keys:
        _CATS = (time.monotonic(), keys, [r["key"] for r in rows if r["n"] >= COMMON])
    return keys


async def common_categories(conn: AsyncConnection) -> list[str]:
    """Cogu ilcede isletmesi bulunan kategoriler (categories'in basi)."""
    return _CATS[2] if await categories(conn) and _CATS else []


def reset_cache() -> None:
    global _AREAS, _CATS
    _AREAS = _CATS = None


def _has(text: str, toks: list[str], name: str) -> bool:
    f = fold(name)
    if not f:
        return False
    if " " in f or len(f) < 4:
        return f" {f} " in f" {text} "
    return any(w == f or (w.startswith(f) and w[len(f):] in _SUFFIX) for w in toks)  # Termede, Samsunda


def resolve_place(text: str, known: list[dict]) -> dict | None:
    """Metinden il/ilce. Il + o ilin ilcesi > yalniz il > tek bir ilde gecen ilce adi."""
    t = fold(text)
    toks = t.split()
    cities = {IL_BY_FOLD[w] for w in toks if w in IL_BY_FOLD} | {
        c for c in IL.values() if " " not in c and _has(t, toks, c)}
    dist = [a for a in known if a["district"] and _has(t, toks, a["district"])]
    in_city = [a for a in dist if a["city"] in cities]
    if in_city:
        a = max(in_city, key=lambda a: a["n"])
        return {"city": a["city"], "district": a["district"], "by": "text"}
    if cities:
        return {"city": min(cities), "district": None, "by": "text"}
    if dist:
        total = sum(a["n"] for a in dist)
        a = max(dist, key=lambda a: a["n"])
        if a["n"] / total >= 0.8:
            return {"city": a["city"], "district": a["district"], "by": "text"}
    return None


def answered_place(answers: list[dict], known: list[dict]) -> dict | None:
    """Kartta secilen konum (location bileseni: {"area_id": il, "district": ilce}). Metinden once gelir."""
    for a in answers:
        raw = a.get("raw")
        if isinstance(raw, dict) and raw.get("area_id"):
            city = IL_BY_FOLD.get(fold(str(raw["area_id"])))
            if not city:
                return None
            d = fold(str(raw.get("district") or ""))
            district = next((k["district"] for k in known if k["city"] == city and k["district"]
                             and fold(k["district"]) == d), None) if d else None
            return {"city": city, "district": district or (str(raw["district"]).strip()[:80] if d else None),
                    "by": "answer"}
    return None


def intent_text(r: dict) -> str:
    c = r.get("constraints") or {}
    m = c.get("matrix") or {}
    parts = [c.get("first_message"), r.get("goal_summary"), m.get("object"), m.get("action"), m.get("need")]
    parts += [str(a.get("value")) for a in c.get("answers", []) if a.get("value")]
    return " ".join(p for p in parts if p)


def _score(row: dict, trade: Trade, own: tuple[str, ...] = ()) -> float | None:
    """own: isin kendi turunun kokleri, isletmeler ust turden aranirken (tirnak isi, kuafor kategorileri): adinda
    isin kendisi gecen one gelir."""
    cats = set(row["cats"] or [])
    name = row["name"]
    if trade.avoid and name_has(name, trade.avoid):
        return None
    hit = bool(own) and name_has(name, own)
    named = hit or bool(trade.name_words) and name_has(name, trade.name_words)
    if cats & set(trade.cats):
        s = 3.0 + named
        if trade.places_by_model:   # modelin sectigi genis listede asil isi bu olan one gelir (yan kategorisi olan degil)
            s += 2.0 * (row.get("category") in trade.cats)
    elif named:
        s = 1.5
    else:
        return None
    s += 2.0 * hit
    s += 1.0 if row["mobile"] else 0.5 if row["phone"] else -2.0
    return s + float(row["conf"] or 0)


async def _fetch(conn: AsyncConnection, trade: Trade, city: str, district: str | None,
                 not_district: str | None = None, own: tuple[str, ...] = ()) -> list[dict]:
    cols = """SELECT n.id, n.name, n.city, n.district, n.source_confidence AS conf,
                     n.attributes ->> 'category' AS category, n.attributes -> 'categories' AS cats,
                     n.attributes ->> 'phone' AS phone, coalesce((n.attributes ->> 'phone_mobile')::boolean, false) AS mobile"""
    rows = await rows_by(
        conn,
        cols + """ FROM core.places_find(%(main)s::text[], %(near)s::text[], %(name)s, %(own)s, %(avoid)s, %(first)s, %(city)s, %(district)s, %(nd)s, %(max)s) AS f(id)
                    JOIN core.nodes n ON n.id = f.id""",
        cols + """
             FROM core.nodes n
            WHERE kind = 'provider' AND source = 'overture' AND status = 'active' AND visibility = 'public'
              AND city = %(city)s
              AND (%(district)s::text IS NULL OR district = %(district)s)
              AND (%(nd)s::text IS NULL OR district IS DISTINCT FROM %(nd)s)
              AND (attributes -> 'categories') ?| %(cats)s::text[]
            LIMIT %(max)s""",
        {"city": city, "district": district, "nd": not_district, "cats": list(trade.cats + trade.near), "max": FOUND_MAX, "main": list(trade.cats),
         "near": list(trade.near), "name": stem_regex(trade.name_words), "own": stem_regex(own), "avoid": stem_regex(trade.avoid), "first": trade.places_by_model})
    out = []
    for r in rows:
        s = _score(r, trade, own)
        if s is not None:
            out.append({**r, "score": s})
    out.sort(key=lambda r: (-r["score"], r["name"]))
    return out


async def _nearest(conn: AsyncConnection, trade: Trade, city: str, limit: int, own: tuple[str, ...] = ()) -> list[dict]:
    """Ilde yoksa (tekne kiralama) baska illerdeki en yakinlar, uzakliga gore; telefonu olmayan
    uzaktan ise yaramaz. km: ilin ortasindan yaklasik
    (ortanca: ili yanlis yazilmis tek tuk kayit merkezi kaydirmaz)."""
    if not trade.cats:
        return []
    await conn.execute("SELECT set_config('jit', 'off', true)")     # birkac yuz satirlik is; derlemesi sorgudan uzun suruyor
    ask = lambda src: f"""WITH c AS (SELECT extensions.st_setsrid(extensions.st_makepoint(
                                 percentile_cont(0.5) WITHIN GROUP (ORDER BY extensions.st_x(g)),
                                 percentile_cont(0.5) WITHIN GROUP (ORDER BY extensions.st_y(g))), 4326)::extensions.geography AS geom
                         FROM (SELECT geom::extensions.geometry AS g FROM core.nodes
                                WHERE kind = 'provider' AND source = 'overture' AND status = 'active' AND visibility = 'public'
                                  AND city = %(city)s AND geom IS NOT NULL LIMIT 200) s),
                x AS MATERIALIZED (
                     SELECT n.id, n.name, n.city, n.district, n.geom, n.source_confidence AS conf, n.attributes ->> 'category' AS category,
                            n.attributes -> 'categories' AS cats, n.attributes ->> 'phone' AS phone,
                            coalesce((n.attributes ->> 'phone_mobile')::boolean, false) AS mobile
                       FROM {src})
           SELECT x.id, x.name, x.city, x.district, x.conf, x.category, x.cats, x.phone, x.mobile,
                  (extensions.st_distance(x.geom, c.geom, false) / 1000)::int AS km
             FROM x, c WHERE c.geom IS NOT NULL ORDER BY km LIMIT %(lim)s"""  # noqa: E731
    got = await rows_by(
        conn, ask("c CROSS JOIN LATERAL core.places_far(%(cats)s::text[], %(city)s, c.geom, 5000) AS f(id) JOIN core.nodes n ON n.id = f.id"),
        ask("""core.nodes n
                      WHERE n.kind = 'provider' AND n.source = 'overture' AND n.status = 'active' AND n.visibility = 'public'
                        AND n.geom IS NOT NULL AND n.city <> %(city)s
                        AND (n.attributes -> 'categories') ?| %(cats)s::text[] AND n.attributes ? 'phone' LIMIT 5000"""),
        {"city": city, "cats": list(trade.cats), "lim": 20 * limit})     # zincirlerin (ayni ad) altinda kalanlar da gelsin
    rows = [r for r in got if _score(r, trade, own) is not None
            and (r["category"] in trade.cats or own and name_has(r["name"], own))]       # uzaktan yalniz asil isi bu olan
    return sorted(rows, key=lambda r: not (own and name_has(r["name"], own)))     # adinda isin konusu gecenler once, sonra uzaklik


def _dedupe(rows: list[dict]) -> list[dict]:
    """Ayni isletme birden cok kaynaktan gelebilir: ayni telefon ya da ayni ad bir kez."""
    seen, out = set(), []
    for r in rows:
        keys = {fold(r["name"])} | ({r["phone"]} if r["phone"] else set())
        if keys & seen:
            continue
        seen |= keys
        out.append(r)
    return out


def _item(r: dict, trade: Trade, asked: set[str]) -> dict:
    direct = bool(set(r["cats"] or []) & set(trade.cats))
    own = next((trade.cat_names[c] for c in (r["category"], *(r["cats"] or [])) if c in trade.cat_names), None)
    return {
        "node_id": str(r["id"]), "name": r["name"], "city": r["city"], "district": r["district"],
        "label": own or trade.local_label if direct or own else catalog().cat_labels.get(r["category"], trade.local_label),
        "reach": "whatsapp" if r["mobile"] else "phone" if r["phone"] else None,
        "asked": str(r["id"]) in asked, **({"km": r["km"]} if r.get("km") else {}),
    }


async def nearby(conn: AsyncConnection, trade: Trade, city: str, district: str | None,
                 asked: set[str] = frozenset(), limit: int = LIMIT, own: tuple[str, ...] = (), far: bool = False) -> dict:
    """_nearby + isletmenin kendi durumu (103): sahibinin gizledigi cikmaz; puani ve sayfasi varsa eklenir. Sira degismez."""
    from app.places import guide   # dongusel ice aktarmayi onler

    r = await _nearby(conn, trade, city, district, asked, limit + HIDDEN_ROOM, own, far)
    know = await guide.info(conn, [x["node_id"] for x in r["items"]])
    items = []
    for x in r["items"]:
        k = know.get(x["node_id"]) or {}
        if k.get("hidden"):
            continue
        items.append({**x, **{f: k[f] for f in ("claimed", "listing_id", "rating") if k.get(f)}})
    items = items[:limit]
    return {**r, "items": items, **({"far": sum(1 for x in items if x.get("km"))} if r.get("far") else {})}


async def _nearby(conn: AsyncConnection, trade: Trade, city: str, district: str | None,
                  asked: set[str] = frozenset(), limit: int = LIMIT, own: tuple[str, ...] = (), far: bool = False) -> dict:
    """far: ilde MIN_LOCAL'dan az varsa baska illerdeki en yakinlar da eklenir (km ile; en sonda)."""
    got = await _fetch(conn, trade, city, district, own=own)
    here = _dedupe(got)
    more: list[dict] = []
    if district and len(here) < MIN_LOCAL:
        more = await _fetch(conn, trade, city, None, not_district=district, own=own)
    rows = _dedupe(here + more)
    more = rows[len(here):]
    rows = rows[:limit]
    if far and len(rows) < MIN_LOCAL:
        n = len(rows)
        rows = _dedupe(rows + await _nearest(conn, trade, city, limit, own))[:limit]
        if len(rows) > n:
            return {"items": [_item(r, trade, asked) for r in rows], "count_here": len(here), "count_city": n,
                    "widened": True, "far": len(rows) - n}
    return {"items": [_item(r, trade, asked) for r in rows],
            "count_here": len(here), "count_city": len(here) + len(more) if district else len(here), **({"more": True} if len(got) >= FOUND_MAX else {}),
            "widened": bool(district) and len(here) < MIN_LOCAL and bool(more)}


async def asked_places(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> set[str]:
    """Bu iste teklif baglantisi hazirlanmis isletmeler."""
    cur = await conn.execute(
        """SELECT DISTINCT n.attributes ->> 'place_node_id' AS pid
             FROM core.auth_tokens t
             JOIN core.nodes n ON n.id::text = t.meta ->> 'provider_node_id' AND n.owner_id = t.owner_id
            WHERE t.owner_id = %s AND t.intent_id = %s AND n.attributes ? 'place_node_id'""",
        (owner_id, intent_id))
    return {r["pid"] for r in await cur.fetchall()}


async def intent_type(conn: AsyncConnection, r: dict) -> Trade | None:
    """Isin turu: modelin kurdugu/secilen tur (constraints.type), eski isler icin constraints.trade,
    yoksa talep metninden katalogdaki tur."""
    c = r.get("constraints") or {}
    for key in (c.get("type"), c.get("trade")):
        if key and (t := by_key(key) or await fetch_type(conn, key)):
            return t
    return trade_for(intent_text(r), c.get("route") or r.get("kind"))


async def last_place(conn: AsyncConnection, owner_id: UUID, r: dict, known: list[dict]) -> dict | None:
    """Kullanicinin ayni roldeki son isinde verdigi yer. Yalniz oneri aramak icin: ise yazilmaz, ekranda nereden
    geldigi soylenir ve degistirilebilir. Hassas isin yeri kullanilmaz; roller birbirini gormez (2.3)."""
    cur = await conn.execute(
        """SELECT constraints, goal_summary FROM core.intents
            WHERE owner_id = %s AND id <> %s AND role_edge_id IS NOT DISTINCT FROM %s
              AND NOT coalesce((constraints ->> 'sensitive_flag')::boolean, false)
            ORDER BY updated_at DESC LIMIT 10""", (owner_id, r["id"], r.get("role_edge_id")))
    for x in await cur.fetchall():
        c = x["constraints"] or {}
        p = c.get("place") or answered_place(c.get("answers", []), known) or resolve_place(intent_text(x), known)
        if p and p.get("city"):
            return {"city": p["city"], "district": p.get("district"), "by": "job"}
    return None


def guide_href(place: dict, *types: Trade | None) -> str | None:
    """Ayni isletmelerin adres ve telefonla listelendigi giris sayfasi (directory.guide_rows)."""
    from app import directory   # dongusel ice aktarmayi onler

    pages = {t.key for t in directory.page_types()}
    t = next((t for t in types if t and t.cats and t.key in pages), None)
    if not t:
        return None
    href = directory.path(place["city"], place.get("district"), t.key)
    parts = href.strip("/").split("/")
    return href if directory.resolve(parts[0], parts[1] if len(parts) == 3 else None, parts[-1]) else None


async def local_for_intent(conn: AsyncConnection, owner_id: UUID, r: dict, found_as: Trade | None = None) -> dict | None:
    """'Platformda uygun kisiler' blogunun yerel isletme kismi. Is turu bulunamazsa None. found_as: isin karsi tarafi
    formulden bulunduysa (agent/counterparts.py) turun genel eslemesi yerine o aranir."""
    c = r.get("constraints") or {}
    if c.get("sensitive_flag"):
        return None
    t = await intent_type(conn, r)
    trade = found_as or (local_trade(t.key) if t else None)
    known = await areas(conn)
    if not trade or not known:
        return None
    if by_route := trade.route_places.get(c.get("route") or r.get("kind")):   # araba kiralamak: galeri degil, oto kiralama
        trade = replace(trade, cats=by_route[0], search_label=by_route[1] or trade.search_label)
    place = c.get("place") or answered_place(c.get("answers", []), known) or resolve_place(intent_text(r), known) \
        or await last_place(conn, owner_id, r, known)
    base = {"trade": trade.local_label, "trade_key": trade.key, "source": ATTRIBUTION}
    if not place:
        return {**base, "needs_place": True, "place": None, "items": []}
    asked = await asked_places(conn, owner_id, r["id"])
    own = trade.name_words if found_as else () if t.key == trade.key else (*t.words, *t.business_words)
    found = await nearby(conn, trade, place["city"], place.get("district"), asked, own=own, far=True)
    return {**base, "needs_place": False, "place": place, "href": None if found_as else guide_href(place, t, trade), **found}
