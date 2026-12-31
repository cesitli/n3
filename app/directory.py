"""Giris sayfalari: /<il>/<is-turu> ve /<il>/<ilce>/<is-turu>.

Sayfa okuyup cikilan bir liste degil, isin ilk adimidir: tur ve konum hazir gelir, ziyaretci islemi (teklif topla,
randevu al, satin al, kirala, sat) secince is o tur ve konumla baslar. Sayfalar sistemdeki kayitlardan degil
katalogdan turer (tur x islem x konum); kayit varsa sayfayi zenginlestirir.

Hangi turun sayfasi olacagi turun tanimindadir (catalog.search_policy): never olan turun sayfasi yoktur (404).
Islemler turun yollarindan, dugme metni yolun tanimindan (journey.start) gelir; sektor koda yazilmaz.

Binlerce bos ya da birbirinin kopyasi sayfanin dizine girmemesi icin:
  * il x tur sayfasi her zaman dizine acilir (ilin ilceleri ve kardes turler sayfayi ozgun kilar);
  * ilce x tur sayfasi acilir ama yalniz o ilcede o turden canli, aramaya acik bir kayit varsa dizine girer
    (yoksa noindex, follow: baglantilari izlenir, kendisi listelenmez);
  * model toplu metin yazmaz; fiyat ve puan uydurulmaz (yalniz dogrulanmis yorum).
Organik siralama ucretli gorunurlukten bagimsizdir (17.4). Model cagrilmaz.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import re
from functools import lru_cache
from uuid import UUID

from psycopg import AsyncConnection, errors

from app import actions, catalog, seo
from app.agent.booking import open_attrs
from app.db.pool import rows_by
from app.places import areas as tr_areas
from app.places import tr
from app.places.tr import IL, fold

MAX_ITEMS = 50

_LIVE = """kind = 'listing' AND visibility = 'public' AND status = 'active'
           AND attributes ->> 'kind' = %(kind)s AND attributes ->> 'search' = 'true'
           AND NOT attributes ? 'unlisted'
           AND (attributes ->> 'expires_at')::timestamptz > now()"""


@lru_cache(maxsize=20_000)
def part(text: str | None) -> str:
    """Adres parcasi: "İlkadım" -> "ilkadim", "kuru_temizleme" -> "kuru-temizleme"."""
    return "-".join(fold((text or "").replace("_", " ")).split())


def path(city: str, district: str | None, type_key: str) -> str:
    return f"/{part(city)}/{part(district)}/{part(type_key)}" if district else f"/{part(city)}/{part(type_key)}"


def page_types() -> list[catalog.Type]:
    """Giris sayfasi olan turler: insan denetiminden gecmis (tohum/paylasilan) ve aramaya kapali olmayan."""
    return _keep("pages", lambda: [t for t in catalog.current().types.values()
                                   if t.tier in ("seed", "shared") and not t.by_model and catalog.search_policy(t.key) != "never"])


def listed_types() -> list[catalog.Type]:
    """Tur listelerinde (ana ekran, ilgili isler, alt turler) gorunen turler: sayfa kurali "content" olan sozluk turleri
    (111) yuzlercedir, listede kalabalik yapar; onlar yazinca bulunur, sayfaya baglanti icerik gelince olur."""
    return [t for t in page_types() if t.pages != "content"]


def resolve(il: str, ilce: str | None, tur: str) -> tuple[str, str | None, catalog.Type] | None:
    """Adres parcalarini il, ilce ve katalog turune cevirir; uymayan adres None (404). ilce None: il sayfasi."""
    city = next((c for c in IL.values() if part(c) == il), None)
    if city is None:
        return None
    district = None
    if ilce is not None:
        district = _districts(city).get(ilce)
        if district is None:
            return None
    t = next((x for x in page_types() if part(x.key) == tur), None)
    return None if t is None else (city, district, t)


@lru_cache(maxsize=100)
def _districts(city: str) -> dict[str, str]:
    """Ilin ilceleri, adres parcasiyla: {"ilkadim": "İlkadım"}."""
    return {part(d): d for d in tr_areas.districts(city)}


@lru_cache(maxsize=100)
def _semtler(city: str) -> dict[str, str | None]:
    """Ildeki mahalle ve koy adi -> ilcesi; ayni ad birden cok ilcedeyse None."""
    out: dict[str, str | None] = {}
    for d in tr_areas.districts(city):
        for m in tr_areas.neighborhoods(city, d):
            k = part(m["name"])
            out[k] = d if out.get(k, d) == d else None
    return out


@lru_cache(maxsize=1)
def _all_districts() -> frozenset[str]:
    return frozenset(k for c in IL.values() for k in _districts(c))


_NOT_NAME = {"belediyesi", "ilcesi", "merkez", "osb", "organize", "sanayi", "bolgesi"}


def moved(il: str, ilce: str, tur: str) -> str | None:
    """Ilce yerine baska bir ad tasiyan adresin dogrusu (301); karsiligi yoksa None (404). Rehberdeki acik veride ilce
    alanina semt (Etlik), yazim hatasi (Istanbuk) ya da baska ilin ilcesi yazilmis kayitlar var; site haritasi bir sure
    bu adresleri de verdi. Semt kendi ilcesine, yazim hatasi dogru ada, ilde olmayan bilinen ilce il sayfasina gider."""
    r = resolve(il, None, tur)
    if r is None or resolve(il, ilce, tur) is not None:
        return None
    city, _, t = r
    ds = _districts(city)
    name = "-".join(w for w in ilce.split("-") if w not in _NOT_NAME)   # "bogazliyan-belediyesi" -> "bogazliyan"
    if len(name) < 3:
        return None
    semt = _semtler(city)
    near = next(iter(difflib.get_close_matches(name, ds, 1, 0.84)), None)
    starts_ = [d for d in ds if d.startswith(name)] if len(name) >= 4 else []      # "eyup" -> "eyupsultan"
    if name in ds:
        return path(city, ds[name], t.key)
    if name in _all_districts() or name == COUNTRY or name in semt and semt[name] is None:
        return path(city, None, t.key)      # baska ilin ilcesi, ulke adi ya da birden cok ilcede gecen mahalle: hangi ilce belli degil
    if name in semt:
        return path(city, semt[name], t.key)
    if near or len(starts_) == 1:
        return path(city, ds[near or starts_[0]], t.key)
    return path(city, None, t.key) if difflib.SequenceMatcher(None, name, il).ratio() >= 0.84 else None


async def moved_guide(conn: AsyncConnection, il: str, ilce: str, tur: str) -> str | None:
    """Mahalle listesinde olmayan ama rehberde gecen yer adi (Batıkent, Bahçeşehir): ilcesi bilinmez, il sayfasina gider."""
    from app.places import search

    if (r := resolve(il, None, tur)) is None:
        return None
    known = any(a["city"] == r[0] and a["district"] and part(a["district"]) == ilce for a in await search.areas(conn))
    return path(r[0], None, r[2].key) if known else None


def _listed_path(city: str, district: str, type_key: str) -> str | None:
    """Site haritasina girecek adres: ilce resmi listede yoksa sayfasi da yoktur, kayit il sayfasinda gorunur."""
    ds = _districts(city)
    return path(city, district if part(district) in ds else None, type_key) if ds else None


# Eski siteden (WordPress) kalan, yenisinde karsiligi olan adresler. Uye profilleri ve tanitim yazilari gibi karsiligi
# olmayanlar 404 kalir: hepsini ana sayfaya gondermeyi Google "bulunamadi" sayar.
OLD_PATHS = {"shop": "/turkiye/urun", "listings": "/turkiye/gayrimenkul", "emlakci-ol": "/turkiye/emlak"}


def _lower(text: str) -> str:
    """Cumle icinde tur adi: "Ev hizmetleri" -> "ev hizmetleri" (Turkce I/İ)."""
    return text[:1].replace("I", "ı").replace("İ", "i").lower() + text[1:] if text else text


def children(t: catalog.Type) -> list[catalog.Type]:
    return [x for x in listed_types() if t.key in x.parents]


def sentences(t: catalog.Type) -> dict[str, str]:
    """Turun islem basina cumlesi (kucuk harfle baslar). Turun kendi cumlesi (catalog say: "ev almak istiyorum")
    once gelir; yoksa yalniz hizmet islemlerinde (teklif, randevu) yolun kalibi tur adiyla kurulur ("elektrikçi
    için teklif almak istiyorum"). Alim, satim, kiralama kalibi her turde dogru cumle kurmadigi ("konaklama
    satmak") icin yalniz turun tanimindaki cumleyle cikar. Randevu yalniz hazir hizmeti olan turde."""
    out: dict[str, str] = {}
    closed = "quote" in catalog.closed_in(t.key)
    for j in catalog.current().journeys.values():
        if j.key not in t.routes or not j.start:
            continue
        if closed and not actions.hold(j.key):   # teklif toplanmayan meslekte yalniz yer ayirtilan islem (randevu) kalir (107)
            continue
        if own := t.say.get(j.key):
            out[j.key] = _lower(own)
        elif j.key in catalog.SERVICE_ROUTES and "/" not in t.label:   # "Spor / pilates" cumlede okunmaz
            if j.key == "booking" and not any(catalog.get(k) and catalog.get(k).offerings for k in catalog.path(t.key)):
                continue
            out[j.key] = j.start.format(tur=_lower(t.label))
    return out


_kept: dict[str, tuple[tuple, list]] = {}


def _keep(name: str, make) -> list:
    """Katalogdan kurulan liste: yuzlerce turle kurmak birkac milisaniye surer ve her sayfa acilisinda istenir (is
    listesi, ana ekran ornekleri); katalog ya da islem sozlugu degisene kadar bellekte durur."""
    acts = actions.current()
    cat, rev = catalog.stamp()
    was = _kept.get(name)
    if was and was[0][0] is cat and was[0][1] is acts and was[0][2:] == (rev, len(acts.proposed)):
        return was[1]
    out = make()
    _kept[name] = ((cat, acts, rev, len(acts.proposed)), out)
    return out


def _phrases() -> list[tuple[str, str, catalog.Type]]:
    """Butun turlerin cumleleri (katlanmis), islemi ve turu."""
    return _keep("phrases", lambda: [(fold(v), k, x) for x in page_types() for k, v in sentences(x).items()])


def example_sentences() -> list[tuple[str, str]]:
    """Listelerde gorunen alt turlerin (islem, cumle) ciftleri: ana ekran ornekleri (equation.examples)."""
    return _keep("examples", lambda: [(k, v) for t in listed_types() if t.parents for k, v in sentences(t).items()])


def said(text: str) -> tuple[str, catalog.Type] | None:
    """Metinde platformun kendi cumlesi (dugme, giris sayfasi, ana ekran ornegi) geciyorsa islemi ve turu bellidir:
    "elektrikçi için teklif almak istiyorum" -> (get_service, elektrik). En uzun cumle kazanir."""
    t = f" {fold(text)} "
    hits = [(len(s), k, x) for s, k, x in _phrases() if f" {s} " in t]
    return max(hits, key=lambda h: h[0])[1:] if hits else None


def _place(city: str, district: str | None, form=str) -> str:
    """"Samsun", "Samsun İlkadım"; "Iğdır Merkez" ili de soyler. form: hal eki (tr.locative)."""
    return form(city if not district else district if district.startswith(city + " ") else f"{city} {district}")


def starts(t: catalog.Type, city: str, district: str | None) -> list[dict]:
    """Isi baslatan dugmeler: turun cumleleri (sentences), konum basta. Dugme adi yolun tanimindan."""
    # Virgulsuz tek cumle: cok isli mesaj gibi bolunmez (split.py); ek uyumu gerekmesin diye "bolgesinde"
    where = _place(city, district)
    js = catalog.current().journeys
    return [{"journey": k, "label": js[k].start_label or js[k].label, "text": f"{where} bölgesinde {text}"}
            for k, text in sentences(t).items()]


async def listing_rows(conn: AsyncConnection, city: str, district: str | None, type_key: str) -> list[dict]:
    cur = await conn.execute(
        f"""SELECT id, name, district, attributes, updated_at FROM core.nodes
             WHERE {_LIVE} AND city = %(city)s AND (%(district)s::text IS NULL OR district = %(district)s)
               AND (attributes ->> 'type' = %(t)s OR attributes -> 'type_path' ? %(t)s)
             ORDER BY updated_at DESC LIMIT %(n)s""",
        {"kind": seo.BUSINESS, "city": city, "district": district, "t": type_key, "n": MAX_ITEMS})
    return [r for r in await cur.fetchall() if seo.indexable(r["attributes"])]


_POSTS = """kind = 'listing' AND visibility = 'public' AND status = 'active'
            AND attributes ->> 'kind' IS DISTINCT FROM %(kind)s AND attributes ? 'search_terms'
            AND NOT attributes ? 'unlisted'
            AND (attributes ->> 'expires_at')::timestamptz > now()"""


def _under(type_key: str) -> list[str]:
    """Tur ve tum alt turleri (ilan/talepte yalniz kendi turu yazili: konut -> gayrimenkul sayfasinda da gorunur)."""
    return [x.key for x in catalog.current().types.values() if type_key in catalog.path(x.key)]


async def post_rows(conn: AsyncConnection, city: str, district: str | None, type_key: str) -> list[dict]:
    """Yerdeki aramaya acik ilan ve talepler (13.13 v1.25): yalniz basligi, onayli alanlari ve resmi."""
    return await _posts(conn, city, district, _under(type_key), MAX_ITEMS)


async def post_nodes(conn: AsyncConnection, city: str, type_key: str) -> list[dict]:
    """Ayni kayitlarin kendisi (id, name, attributes): fiyatini okuyan icin (agent/peers)."""
    return [r for r in await _post_nodes(conn, city, None, _under(type_key), MAX_ITEMS) if seo.indexable(r["attributes"] or {})]


async def _post_nodes(conn: AsyncConnection, city: str, district: str | None, types: list[str], limit: int) -> list[dict]:
    return await rows_by(
        conn,
        """SELECT n.id, n.name, n.attributes FROM core.listing_posts(%(city)s, %(district)s, %(ts)s::text[], %(kind)s, %(n)s) WITH ORDINALITY AS f(id, nth)
             JOIN core.nodes n ON n.id = f.id ORDER BY f.nth""",
        f"""SELECT id, name, attributes FROM core.nodes
             WHERE {_POSTS} AND attributes #>> '{{area,city}}' = %(city)s
               AND (%(district)s::text IS NULL OR attributes #>> '{{area,district}}' = %(district)s)
               AND attributes ->> 'type' = ANY(%(ts)s)
             ORDER BY created_at DESC LIMIT %(n)s""",
        {"kind": seo.BUSINESS, "city": city, "district": district, "ts": types, "n": limit})


async def _posts(conn: AsyncConnection, city: str, district: str | None, types: list[str], limit: int) -> list[dict]:
    out = []
    for r in await _post_nodes(conn, city, district, types, limit):
        a = r["attributes"] or {}
        if not seo.indexable(a):
            continue
        out.append({"name": r["name"], "url": seo.url_for(r["id"], r["name"], a), "path": seo.path_for(r["id"], r["name"], a),
                    "side": a.get("side"), "district": (a.get("area") or {}).get("district"),
                    "facts": [f"{f['label']}: {f['value']}" for f in (a.get("fields") or [])[:3]]})
    return out


async def ratings(conn: AsyncConnection, ids: list[UUID]) -> dict[str, dict]:
    """Her sayfanin dogrulanmis yorum ozeti (013 yoksa bos)."""
    from app.agent import reviews

    out = {}
    for i in ids:
        if rv := await reviews.public(conn, i, limit=1):
            out[str(i)] = rv
    return out


async def _counts(conn: AsyncConnection, city: str) -> dict[tuple[str, str], int]:
    """Ilde (ilce, tur) basina canli, aramaya acik kayit sayisi (tur ve ustleri)."""
    cur = await conn.execute(
        f"""SELECT district, attributes FROM core.nodes WHERE {_LIVE} AND city = %(city)s""",
        {"kind": seo.BUSINESS, "city": city})
    out: dict[tuple[str, str], int] = {}
    for r in await cur.fetchall():
        a = r["attributes"] or {}
        if not seo.indexable(a):
            continue
        for k in {a.get("type"), *(a.get("type_path") or [])} - {None}:
            out[(r["district"], k)] = out.get((r["district"], k), 0) + 1
    return out


async def nearby(conn: AsyncConnection, city: str, district: str | None, t: catalog.Type) -> dict:
    """Ic baglantilar katalogdan ve il/ilce listesinden kurulur (kayit sayisi yalniz siralar):
    il sayfasinda ilin ilceleri, ilce sayfasinda ilin diger ilceleri; ayni yerde alt ve kardes turler."""
    counts = await _counts(conn, city)
    n = lambda d, k: sum(v for (dd, kk), v in counts.items() if kk == k and (d is None or dd == d))
    ds = [d for d in tr_areas.districts(city) if d != district]
    ds.sort(key=lambda d: -n(d, t.key))
    kids = children(t)
    sibs = [x for x in listed_types() if x.key != t.key and set(x.parents) & set(t.parents)] if t.parents else []
    rel = sorted(kids + sibs, key=lambda x: -n(district, x.key))[:16]
    return {
        "districts": [{"href": path(city, d, t.key), "label": d, "n": n(d, t.key)} for d in ds],
        "types": [{"href": path(city, district, x.key), "label": x.label, "n": n(district, x.key)} for x in rel],
        "up": [{"href": path(city, None, t.key), "label": f"{city} {_lower(t.label)}"}] if district else [],
    }


GUIDE_LIMIT = 12
NEAR_LIMIT = 6


async def guide_rows(conn: AsyncConnection, city: str, district: str | None, t: catalog.Type) -> list[dict]:
    """Rehberdeki (acik veri, Overture) uye olmayan isletmeler: ad, tur adi, ilce ve isletmenin kendi yayimladigi
    telefon, adres ve web sitesi (proje sahibi istedi: iletisimsiz liste ise yaramaz, sahte sanilir; v1.26).
    Satira dokununca pencere acilir (places/guide.py, v1.31). Puan yalniz burada tamamlanan isten gelir. Siralama koddadir, model secmez (places.search)."""
    return (await _guide(conn, city, district, t))[0]


async def _guide(conn: AsyncConnection, city: str, district: str | None, t: catalog.Type) -> tuple[list[dict], list[dict]]:
    """(buradakiler, yakindakiler): burada hic isletme yoksa en yakin ilce ve illerdekiler; gelen kisi eli bos donmez."""
    from app.places import search
    from app.places.trades import by_key

    trade = by_key(t.key)
    if trade is None:
        return [], []
    try:
        async with conn.transaction():   # rehber yoksa ya da sorgu bozulursa sayfa yine acilir
            here = await search.nearby(conn, trade, city, district, limit=GUIDE_LIMIT)
            items = [x for x in here["items"] if not x.get("km") and (not district or x["district"] == district)]
            near = [] if items else here["items"] or (await search.nearby(conn, trade, city, None, limit=NEAR_LIMIT, far=True))["items"]
    except Exception:   # noqa: BLE001
        return [], []
    return await _rows(conn, items), await _rows(conn, near[:NEAR_LIMIT])


async def _rows(conn: AsyncConnection, items: list[dict]) -> list[dict]:
    if not items:
        return []
    cur = await conn.execute(
        """SELECT id::text AS id, attributes ->> 'phone' AS phone, attributes ->> 'address' AS address,
                  attributes ->> 'website' AS website
             FROM core.nodes WHERE id = ANY(%s::uuid[]) AND kind = 'provider' AND visibility = 'public'""",
        ([x["node_id"] for x in items],))
    extra = {row["id"]: row for row in await cur.fetchall()}
    out = []
    for x in items:
        e = extra.get(x["node_id"]) or {}
        web = e.get("website") or None
        out.append({"id": x["node_id"], "rating": x.get("rating"), "claimed": bool(x.get("claimed")), "listing_id": x.get("listing_id"),
                    "name": x["name"], "label": x["label"], "district": x["district"], "city": x["city"], "km": x.get("km"), "phone": e.get("phone"),
                    "address": e.get("address"),
                    "website": web if web and web.startswith(("https://", "http://")) else None})
    return out


_GUIDE_PATHS: tuple[float, set[str]] | None = None
_GUIDE_LOCK = asyncio.Lock()
_PAGES = "SELECT city, district, key FROM core.place_pages WHERE key = ANY(%s::text[])"
_PAGES_SCAN = """SELECT DISTINCT n.city, n.district, c.key
                   FROM core.nodes n, LATERAL jsonb_array_elements_text(n.attributes -> 'categories') AS c(key)
                  WHERE n.kind = 'provider' AND n.source = 'overture' AND n.status = 'active' AND n.visibility = 'public'
                    AND n.city IS NOT NULL AND n.district IS NOT NULL AND c.key = ANY(%s::text[])"""


async def guide_paths(conn: AsyncConnection, types: set[str]) -> set[str]:
    """Rehberde (acik veri) o turden isletmesi olan ilce sayfalari; 1 saat onbellek. Hazir ozetten okunur (110): rehberi
    tur tur taramak, sunucu yeni acildiginda site haritasini dakikalarca bekletiyordu. Ayni anda gelen istekler tek okumayi bekler."""
    import time

    from app.places.trades import by_key

    global _GUIDE_PATHS
    async with _GUIDE_LOCK:
        if _GUIDE_PATHS and time.monotonic() - _GUIDE_PATHS[0] < 3600:
            return _GUIDE_PATHS[1]
        of: dict[str, list[str]] = {}          # kategori -> turler
        for k in sorted(types):
            for c in (t.cats if (t := by_key(k)) else ()):
                of.setdefault(c, []).append(k)
        rows = None
        for q in (_PAGES, _PAGES_SCAN):      # ozet (110) yoksa rehber bir kez okunur
            try:
                async with conn.transaction():
                    rows = await (await conn.execute(q, (list(of),))).fetchall()
                break
            except errors.UndefinedTable:
                continue
            except Exception:   # noqa: BLE001
                return set()
        out = {p for r in rows or () for k in of[r["key"]] if (p := _listed_path(r["city"], r["district"], k))}
        _GUIDE_PATHS = (time.monotonic(), out)
        return out


async def page_data(conn: AsyncConnection, city: str, district: str | None, t: catalog.Type) -> dict:
    rows = await listing_rows(conn, city, district, t.key)
    rv = await ratings(conn, [r["id"] for r in rows])
    items = []
    for r in rows:
        a = r["attributes"] or {}
        p = a.get("place") or {}
        offers = [o.get("name") for o in a.get("offerings") or [] if o.get("name")]
        items.append({"name": r["name"], "url": seo.url_for(r["id"], r["name"], a),
                      "path": seo.path_for(r["id"], r["name"], a),
                      "type_label": a.get("type_label"), "neighborhood": p.get("neighborhood") or (
                          r["district"] if not district else None),
                      "offerings": offers[:4], "booking": "booking" in (open_attrs(a).get("capabilities") or []),
                      "rating": rv.get(str(r["id"]))})
    # dogrulanmis yorumu olanlar once (puan, sonra sayi); gerisi en son guncellenen sirasiyla kalir
    items.sort(key=lambda x: (x["rating"] is None, -(x["rating"] or {}).get("avg", 0), -(x["rating"] or {}).get("count", 0)))
    from app import equation

    ways = (await equation.rows(conn))["journeys"]
    res = {x["key"]: x["result"] for x in ways}
    here, near = await _guide(conn, city, district, t)
    shown = {str(r["id"]) for r in rows}   # sahibi sayfasini acmis isletme bir kez listelenir: sayfasiyla
    return {"city": city, "district": district, "type": t, "items": items,
            "starts": [{**x, "result": res.get(x["journey"])} for x in starts(t, city, district)],
            "posts": await post_rows(conn, city, district, t.key),
            "guide": [g for g in here if g["listing_id"] not in shown],
            "setup": next((x for x in ways if actions.is_setup(x["key"])), None),       # sayfa kurma islemi: adi ve sonucu sozlukten
            "near": near,       # yalniz burada hic isletme yoksa; sayfayi dizine sokmaz (indexable)
            "path": path(city, district, t.key), "nearby": await nearby(conn, city, district, t)}


def indexable(d: dict) -> bool:
    """Il sayfasi her zaman; ilce sayfasi yalniz o ilcede gercek icerik varsa: canli, aramaya acik bir kayit
    (isletme, ilan, talep) ya da rehberdeki isletme (acik veri; v1.26, proje sahibi istedi). Sozluk turunde (pages
    "content", 111) il sayfasi da yalniz icerikle girer: bos ve birbirine benzeyen binlerce sayfa siteyi zayiflatir."""
    content = bool(d["items"]) or bool(d.get("posts")) or bool(d.get("guide"))
    if getattr(d.get("type"), "pages", None) == "content":
        return content
    return d["district"] is None or content


def _where(d: dict) -> str:
    return f"{d['district']}/{d['city']}" if d["district"] else d["city"]


def _search_journeys(t: catalog.Type) -> list[catalog.Journey]:
    """Sayfanin basligina giren yollar, yolun tanimindaki siraya gore (journey.search.order). Cumlesi kurulamayan
    turde ("camcı / PVC") turun yollari; randevu yalniz cumlesi varsa (hazir hizmeti olan tur)."""
    js = catalog.current().journeys
    keys = list(sentences(t)) or [k for k in js if k in t.routes and js[k].start and k != "booking"
                                  and "quote" not in catalog.closed_in(t.key)]      # teklif toplanmayan meslek (107)
    if "price" in catalog.closed_in(t.key):      # teklif kisiye ozel verilir ama baslik fiyat vaat etmez (131)
        keys = [k for k in keys if actions.hold(k)]
    return sorted((js[k] for k in keys), key=lambda j: j.search.get("order", 99))


def _verbs(t: catalog.Type, room: int) -> str:
    """"Randevu Al, Fiyat Al": once her yolun ilk fiili, yer kalirsa ikincileri. Fiiller yolun tanimindan
    (journey.search.verbs; yoksa dugme adi): yeni bir islem eklenince basligi da kendiliginden dogru cikar."""
    vs = [j.search.get("verbs") or [_lower(j.start_label or j.label)] for j in _search_journeys(t)]
    out: list[str] = []
    for v in [v[0] for v in vs] + [x for v in vs for x in v[1:]]:
        if v not in out and (not out or len(", ".join([*out, v])) <= room):
            out.append(v)
    return tr.heading(", ".join(out) or "iş başlat")


def _names(d: dict, room: int) -> str:
    """"Listede Duru Halı Yıkama, Asil Halı var.": sayfadaki firma adlari, sayfa sirasiyla, en cok uc ad (proje
    sahibi istedi). Uzun ilk ad yeri tek basina doldurursa siradaki addan baslanir; kendi sayfasini acan firma
    varsa hep ondan baslanir. Adin icinde telefon varsa o ad yazilmaz."""
    names = dict.fromkeys(" ".join(str(x.get("name") or "").split()) for x in [*d["items"], *(d.get("guide") or [])])
    ok = [n for n in names if n and not re.search(r"\d(?:[\s().-]*\d){6}", n)]
    best: list[str] = []
    for i in range(1 if d["items"] else len(ok)):
        out: list[str] = []
        for n in ok[i:]:
            if len(out) < 3 and len(f"Listede {', '.join([*out, n])} var.") <= room:
                out.append(n)
        best = out if len(out) > len(best) else best
    return f"Listede {', '.join(best)} var." if best else ""


def _pitch(t: catalog.Type, where: str, found: str = "", d: dict | None = None) -> str:
    """Aciklama: soru, firma adlari, her niyet icin ne yapilacagi, bolgede ne var, sonuc. Sozler yolun tanimindan; sigmayan cumle hic yazilmaz,
    cumle ortadan kesilmez. Telefon ve adres girmez."""
    js = _search_journeys(t)
    name = _lower(t.label.split(" / ")[0])   # "Özel ders / kurs" cumlede "özel ders"
    ask = next((j.search["ask"] for j in js if j.search.get("ask")), None)
    head = (ask.format(yerde=where, tur=name, mi=tr.question(name)) if ask else f"{where} {name}: {_lower(_verbs(t, 60))}.")
    lines = [j.search["line"] for j in js if j.search.get("line")]
    out = seo._cut(head, seo.DESC_MAX)
    names = _names(d, seo.DESC_MAX - len(out) - 2 - len(lines[0] if lines else "")) if d else ""   # ilk is cumlesine yer kalir
    for x in (names, *lines, found, "İş bir sonuçla kapansın."):
        if x and len(f"{out} {x}") <= seo.DESC_MAX:
            out = f"{out} {x}"
    return out


def title(d: dict) -> str:
    """"Sakarya Kuaför: Randevu Al, Fiyat Al", "İlkadım Elektrikçi: Fiyat Al, Teklif Karşılaştır · Samsun"."""
    head = tr.heading(f"{d['district'] or d['city']} {d['type'].label}")
    tail = f" · {d['city']}" if d["district"] else ""
    return seo._cut(f"{head}: {_verbs(d['type'], seo.TITLE_MAX - len(head) - len(tail) - 2)}{tail}", seo.TITLE_MAX)


def description(d: dict) -> str:
    n, m = len(d["items"]), len(d.get("posts") or [])
    found = ", ".join(v for v in (f"{n} işletme sayfası" if n else None, f"{m} ilan ve talep" if m else None) if v)
    return _pitch(d["type"], _place(d["city"], d["district"], tr.locative), f"Bölgede {found} var." if found else "", d)


def crumb_ld(crumbs: list[dict]) -> str:
    """Ilan sayfasindaki yol (13.16) arama sonucunda da gorunsun: BreadcrumbList. crumbs: [{label, href}]."""
    items = [{"name": "Çeşitli İlanlar", "item": seo.base() + "/"}, *({"name": c["label"], "item": seo.base() + c["href"]} for c in crumbs)]
    return json.dumps({"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i + 1, **c} for i, c in enumerate(items)]}, ensure_ascii=False).replace("<", "\\u003c")


def json_ld(d: dict) -> str:
    base = seo.base()
    crumbs = [{"name": "Çeşitli İlanlar", "item": base + "/"},
              {"name": f"{d['city']} {_lower(d['type'].label)}", "item": base + path(d["city"], None, d["type"].key)}]
    if d["district"]:
        crumbs.append({"name": f"{d['district']} {_lower(d['type'].label)}", "item": base + d["path"]})
    area = {"@type": "AdministrativeArea", "name": _where(d).replace("/", ", ")}
    data: list[dict] = [
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": i + 1, **c} for i, c in enumerate(crumbs)]},
    ]
    if d["type"].routes & catalog.SERVICE_ROUTES:   # hizmet turu; alim-satim turunde (konut, otomobil) Service yazilmaz
        data.append({"@context": "https://schema.org", "@type": "Service", "serviceType": d["type"].label,
                     "areaServed": area, "url": base + d["path"],
                     "provider": {"@type": "Organization", "name": "Çeşitli İlanlar", "url": base + "/"}})
    if d["items"]:
        data.append({"@context": "https://schema.org", "@type": "ItemList", "name": title(d),
                     "itemListElement": [{"@type": "ListItem", "position": i + 1, "url": x["url"], "name": x["name"]}
                                         for i, x in enumerate(d["items"])]})
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


async def sitemap_paths(conn: AsyncConnection) -> list[str]:
    """Dizine girecek giris sayfalari: her il x tur; ilce x tur yalniz canli, aramaya acik kayit varsa."""
    types = {t.key for t in page_types()}
    always = sorted(t.key for t in listed_types())     # sozluk turunun (111) il sayfasi yalniz icerikle girer
    out = [country_path(k) for k in always] + [path(c, None, k) for c in IL.values() for k in always]
    cur = await conn.execute(
        f"""SELECT DISTINCT city, district, attributes FROM core.nodes
             WHERE {_LIVE} AND city IS NOT NULL AND district IS NOT NULL""", {"kind": seo.BUSINESS})
    seen: set[str | None] = set()
    for r in await cur.fetchall():
        a = r["attributes"] or {}
        if not seo.indexable(a):
            continue
        for k in {a.get("type"), *(a.get("type_path") or [])} & types:
            seen.add(_listed_path(r["city"], r["district"], k))
    # Ayni yer ve turdeki binlerce katalog urunu tek satir doner
    cur = await conn.execute(f"""SELECT DISTINCT jsonb_strip_nulls(jsonb_build_object('type', attributes -> 'type', 'search', attributes -> 'search',
                                        'search_terms', attributes -> 'search_terms', 'area', jsonb_build_object(
                                            'city', attributes #> '{{area,city}}', 'district', attributes #> '{{area,district}}'))) AS attributes
                                   FROM core.nodes WHERE {_POSTS} AND attributes #>> '{{area,district}}' IS NOT NULL""", {"kind": seo.BUSINESS})
    for r in await cur.fetchall():
        a = r["attributes"] or {}
        if seo.indexable(a):
            for k in set(catalog.path(a.get("type"))) & types:
                seen.add(_listed_path(a["area"]["city"], a["area"]["district"], k))
    seen.discard(None)
    seen |= await guide_paths(conn, types)
    gated = {part(k) for k in types - set(always)}     # bir kez: binlerce adresin her birinde yeniden kurulunca site 20 saniye donuyordu
    for p in list(seen):     # icerikli ilce sayfasi olan sozluk turunun il sayfasi da icerik tasir (ilcelerden)
        parts = p.strip("/").split("/")
        if len(parts) == 3 and parts[2] in gated:
            seen.add(f"/{parts[0]}/{parts[2]}")
    return out + sorted(set(seen) - set(out))


ASK_BAR = "<p class=\"g-ask\" hidden><button type=\"button\" class=\"btn primary\" data-ask-picked>Seçtiklerime sor</button></p>"


def _of_side(d: dict, side: str) -> dict | None:
    """Sayfanin, isteyenin (demand) ya da sunanin (supply) ilk islemi: islem sozlugunden, adi burada yazmaz."""
    return next((s for s in d["starts"] if (a := actions.get(s["journey"])) and a.side == side), None)


def _guide_ul(d: dict) -> str:
    """Rehber listesi; satirdaki "Sor" turun isteyen tarafinin cumlesiyle baslar, islemi olmayan turde cikmaz."""
    from html import escape as e

    s = _of_side(d, "demand")
    return "<ul class=\"dir guide\"" + (f" data-text=\"{e(s['text'])}\"" if s else "") + ">"


def _guide_li(x: dict, d: dict) -> str:
    """Rehberdeki isletme: adi (dokununca pencere), adresi ve hemen yapilabilecekler. Telefon ve adres sayfada durur,
    Google aciklamasina alinmaz (data-nosnippet); firma adi alinabilir."""
    from html import escape as e
    from urllib.parse import quote

    away = x["city"] != d["city"] or bool(d["district"]) and x["district"] != d["district"]
    spot = f"{x['city']}, yaklaşık {x['km']} km" if x.get("km") else x["district"] if away or not d["district"] else None
    sub = " · ".join(v for v in (x["label"], spot) if v)
    star = f" <span class=\"g-star\">★ {x['rating']['avg']:.1f} ({x['rating']['count']})</span>".replace(".", ",", 1) if x.get("rating") else ""
    where = ", ".join(dict.fromkeys(v for v in (x["name"], x["address"], x["district"], x["city"]) if v))
    s = _of_side(d, "demand")
    acts = [f"<button type=\"button\" class=\"btn g-go\" aria-label=\"{e(x['name'])} işletmesine sor\">Sor</button>" if s else None,
            f"<span data-nosnippet><a href=\"tel:{e(x['phone'])}\" class=\"btn\">Ara</a></span>" if x["phone"] else None,
            f"<a class=\"btn\" href=\"https://www.google.com/maps/search/?api=1&amp;query={quote(where)}\" rel=\"nofollow noopener\" target=\"_blank\">Yol tarifi</a>",
            f"<a class=\"btn\" href=\"{e(x['website'])}\" rel=\"nofollow ugc noopener\" target=\"_blank\">Web sitesi</a>" if x["website"] else None,
            f"<label class=\"g-pick\"><input type=\"checkbox\" aria-label=\"{e(x['name'])}: birlikte sorulacaklara ekle\"> Seç</label>" if s else None]
    reach = " · ".join(e(v) for v in (x["phone"], x["address"]) if v)
    return (f"<li data-place=\"{e(x['id'])}\"><button type=\"button\" class=\"g-name\">{e(x['name'])}</button>{star}"
            + (f"<br><small>{e(sub)}</small>" if sub else "") + (f"<br><small><span data-nosnippet>{reach}</span></small>" if reach else "")
            + "<div class=\"g-acts\" data-nosnippet>" + "".join(a for a in acts if a) + "</div>"
            + ("" if x.get("claimed") else "<button type=\"button\" class=\"linkish g-mine\">İşletme senin mi? Üzerine al</button>") + "</li>")


def _sides(d: dict) -> list[str]:
    """Denklemin islem satiri iki tarafa ayrilir: arayan ve sunan. Dugmelerin adi ve sonucu islem sozlugunden gelir; ture yeni
    islem eklenince burada kendiliginden cikar. Sayfa kurma da sunan tarafin islemidir ve her aktore aciktir."""
    from html import escape as e

    from app.places.trades import by_key

    t, place = d["type"], d["district"] or d["city"]
    give = [s for s in d["starts"] if (a := actions.get(s["journey"])) and a.side == "supply"]
    want = [s for s in d["starts"] if s not in give]
    if (w := d.get("setup")) and (not give or ((tr_ := by_key(t.key)) is not None and tr_.cats)):
        give = [*give, {"journey": w["key"], "label": w["label"], "result": w["result"],
                        "text": f"{_place(d['city'], d['district'])} bölgesindeki {_lower(t.label)} işletmem için sayfa kurmak istiyorum"}]
    empty = not (d["items"] or d.get("posts") or d.get("guide"))
    wait = sum(1 for x in d.get("posts") or [] if x["side"] == "demand")
    out = [f"<p>{e(tr.locative(place))} ilk işi sen başlat: tür ve konum hazır.</p>"] if empty else []
    for head, note, rows in (("Arıyorsan", "", want),
                             ("Sunuyorsan", f"{tr.locative(place)} şu an {wait} {_lower(t.label)} talebi yayında." if wait
                              else "Kişi, işletme, dernek, kooperatif ya da kurum olman fark etmez.", give)):
        if rows:
            out.append(f"<h2>{head}</h2>" + (f"<p>{e(note)}</p>" if note else "") + "<ul class=\"starts\">" + "".join(
                f"<li><a class=\"btn\" href=\"/\" data-start=\"{e(s['text'])}\" data-journey=\"{e(s['journey'])}\">{e(s['label'])}</a>"
                + (f" <small class=\"muted\">= {e(s['result'])}</small>" if s.get("result") else "") + "</li>" for s in rows) + "</ul>")
    return out


def render(d: dict) -> str:
    """Giris sayfasinin duz HTML hali (metin kacislanir; yalniz site ici baglanti). Dugmeler isi baslatir
    (chat.js data-start); betik yoksa ana sayfaya gider."""
    from html import escape as e

    t = d["type"]
    # Denklemin "Ne" ve "Nerede" satiri hazir; kisi islemi secer, sonucu islemin tanimindan gorur
    out = [f"<h1>{e(d['district'] or d['city'])} {e(_lower(t.label))}</h1>",
           (f"<dl class=\"eq-fix\"><dt>Ne</dt><dd>{e(tr.capital(t.label))}</dd><dt>Nerede</dt><dd>{e(_where(d))}</dd>"
            "<dt>İşlem</dt><dd>aşağıdan seç</dd></dl>")]
    out += _sides(d)
    if d["items"]:
        out.append(f"<h2>{e(_where(d))} içinde sayfası olan işletmeler</h2><ul class=\"dir\">")
        for x in d["items"]:
            sub = " · ".join(v for v in (x["type_label"], x["neighborhood"],
                                         f"{x['rating']['avg']:.1f}/5 ({x['rating']['count']} yorum)" if x["rating"] else None,
                                         "online randevu" if x["booking"] else None) if v)
            out.append(f"<li><a href=\"{e(x['path'])}\">{e(x['name'])}</a>"
                       + (f"<br><small>{e(sub)}</small>" if sub else "")
                       + (f"<br><small>{e(', '.join(x['offerings']))}</small>" if x["offerings"] else "") + "</li>")
        out.append("</ul>")
    if d.get("posts"):
        out.append(f"<h2>{e(_where(d))} içinde yayındaki ilan ve talepler</h2><ul class=\"dir\">")
        for x in d["posts"]:
            sub = " · ".join(v for v in ("İlan" if x["side"] == "supply" else "Talep", x["district"] if not d["district"] else None,
                                         *x["facts"]) if v)
            out.append(f"<li><a href=\"{e(x['path'])}\">{e(x['name'])}</a><br><small>{e(sub)}</small></li>")
        out.append("</ul>")
    if d.get("guide"):
        # Uye olmayan isletmeler: kaynak ve lisans yazilir; sahibi sayfasini acabilir ya da kaldirilmasini ister
        out.append(f"<h2>{e(_where(d))} içinde rehberdeki işletmeler</h2>" + _guide_ul(d))
        out += [_guide_li(x, d) for x in d["guide"]]
        out.append("</ul>" + ASK_BAR + "<p class=\"small\">Bir işletmeye dokun: onunla iş başlat ya da işletme seninse üzerine al. "
                   "Bilgiler açık veriden: Overture Maps Foundation (CDLA Permissive 2.0); puan yalnız burada tamamlanan işten gelir. "
                   "İşletmen listede yok mu? <button type=\"button\" class=\"linkish\" "
                   "data-start=\"İşletmem için sayfa kurmak istiyorum\">Sayfanı aç</button>. "
                   "Listede görünmek istemiyor musun? <a href=\"/iletisim\">Kaldırılmasını iste</a>.</p>")
    if d.get("near"):
        out.append("<h2>En yakındaki işletmeler</h2>" + _guide_ul(d) + "".join(_guide_li(x, d) for x in d["near"]) + "</ul>" + ASK_BAR
                   + "<p class=\"small\">Bilgiler açık veriden: Overture Maps Foundation (CDLA Permissive 2.0).</p>")
    if fields := [f.label for f in catalog.fields_for(t.key)][:8]:
        out.append(f"<p>Sana soracaklarımız: {e(', '.join(fields))}.</p>")
    if offers := [n for n, _ in t.offerings][:10]:
        out.append(f"<p>Sık istenenler: {e(', '.join(offers))}.</p>")
    nb = d["nearby"]
    if not d["district"] and nb["districts"]:
        out.append(LOCATE)
    for key, head in (("up", "Tüm il"), ("types", f"{d['district'] or d['city']} içinde ilgili işler"),
                      ("districts", f"{d['city']} içinde ilçeler")):
        if links := nb[key]:
            out.append(f"<h2>{e(head)}</h2><ul class=\"links\">" + "".join(
                f"<li><a href=\"{e(x['href'])}\">{e(x['label'])}</a></li>" for x in links) + "</ul>")
    # data-*: ana ekrandaki denklem bu sayfanin turu ve konumuyla hazir gelir (chat.js Eq.preset)
    return (f'<article id="ssr" class="ssr" data-type="{e(t.key)}"{_type_data(t)} data-city="{e(d["city"])}"'
            + (f' data-district="{e(d["district"])}"' if d["district"] else "") + ">" + "".join(out) + "</article>")


COUNTRY = "turkiye"   # turun ulke sayfasi: /turkiye/<tur> (il adlarindan biri olamaz)


def _type_data(t: catalog.Type) -> str:
    """Tur listelerinde olmayan turun (111) adi ve islemleri: denklem sayfanin turunu bunlardan kurar (chat.js Eq.preset)."""
    from html import escape as e

    if t.pages != "content":
        return ""
    return f' data-type-label="{e(tr.capital(t.label))}" data-journeys="{e(" ".join(sentences(t)))}"'


def country_path(type_key: str) -> str:
    return f"/{COUNTRY}/{part(type_key)}"


def country_title(t: catalog.Type) -> str:
    """"Elektrikçi: 81 İlde Fiyat Al, Teklif Karşılaştır": fiiller yolun tanimindan."""
    head = f"{tr.heading(t.label)}: 81 İlde "
    return seo._cut(head + _verbs(t, seo.TITLE_MAX - len(head)), seo.TITLE_MAX)


def country_description(t: catalog.Type) -> str:
    return _pitch(t, "81 ilde")


def render_country(t: catalog.Type) -> str:
    """Turun ulke sayfasi (/turkiye/elektrik): il belirtmeyen arama icin; 81 ilin giris sayfasina baglanir."""
    from html import escape as e

    label = tr.capital(t.label)
    says = list(sentences(t).values())
    out = [f"<h1>{e(label)} – Türkiye</h1>",
           f"<p class=\"muted\">{e(label)}: ilini seç; tür ve konum hazır gelir, işlemi sen seçersin"
           + (f" ({e('; '.join(says))})" if says else "") + ".</p>",
           "<h2>İller</h2><ul class=\"links\">"
           + "".join(f"<li><a href=\"{e(path(c, None, t.key))}\">{e(c)} {e(_lower(t.label))}</a></li>"
                     for c in sorted(IL.values(), key=lambda c: c.replace("İ", "I")))
           + "</ul>"]
    kids = children(t)
    if kids:
        out.append("<h2>Alt türler</h2><ul class=\"links\">" + "".join(
            f"<li><a href=\"{e(country_path(k.key))}\">{e(tr.capital(k.label))}</a></li>" for k in kids) + "</ul>")
    return f'<article id="ssr" class="ssr" data-type="{e(t.key)}"{_type_data(t)}>' + "".join(out) + "</article>"


HUB_TYPES, HUB_POSTS = 12, 6
_HUB = "SELECT key, count(DISTINCT district) AS n FROM core.place_pages WHERE city = %s GROUP BY key"


async def city_data(conn: AsyncConnection, city: str) -> dict:
    """Il sayfasindaki "su an": rehberde isletmesi en cok ilcede bulunan isler ve en yeni talep ve ilanlar."""
    from app.places.trades import by_key

    try:
        async with conn.transaction():
            n = {r["key"]: r["n"] for r in await (await conn.execute(_HUB, (city,))).fetchall()}
    except errors.Error:      # 110 kurulmamis: liste cikmaz, sayfa acilir
        n = {}
    works = [(max((n.get(c, 0) for c in tr_.cats), default=0), t) for t in listed_types() if (tr_ := by_key(t.key))]
    works = sorted((x for x in works if x[0]), key=lambda x: (-x[0], x[1].label))[:HUB_TYPES]
    posts = await _posts(conn, city, None, list(catalog.current().types), MAX_ITEMS)
    want, give = [x for x in posts if x["side"] == "demand"], [x for x in posts if x["side"] != "demand"]
    return {"works": [{"label": t.label, "href": path(city, None, t.key), "n": k} for k, t in works],
            "posts": [*want[:HUB_POSTS], *give[:max(2, HUB_POSTS - len(want))]]}


LOCATE = "<p><button type=\"button\" class=\"btn\" data-locate>Bulunduğum ilçeyi aç</button> <small class=\"muted\" role=\"status\"></small></p>"


def _now(city: str, d: dict) -> list[str]:
    from html import escape as e

    out = []
    if d.get("works"):
        out.append(f"<h2>{e(tr.locative(city))} işletmesi olan işler</h2><ul class=\"links\">" + "".join(
            f"<li><a href=\"{e(x['href'])}\">{e(x['label'])}</a> <small>{x['n']} ilçede</small></li>" for x in d["works"]) + "</ul>")
    if d.get("posts"):
        out.append(f"<h2>{e(tr.locative(city))} şu an yayında</h2><ul class=\"dir\">" + "".join(
            f"<li><a href=\"{e(x['path'])}\">{e(x['name'])}</a><br><small>"
            + e(" · ".join(v for v in ("İlan" if x["side"] == "supply" else "Talep", x["district"], *x["facts"]) if v)) + "</small></li>" for x in d["posts"]) + "</ul>")
    return out


def render_city(city: str, d: dict | None = None) -> str:
    """Il sayfasi (/samsun): denklemin "Nerede" satiri hazir. Turler bu ilin giris sayfalarina, ilceler listelenir."""
    from html import escape as e

    from app import equation

    out = [f"<h1>{e(city)}</h1>",
           f"<p class=\"muted\">{e(city)} için ne yapmak istiyorsun? Türü seç; konum hazır gelir, işlemi sen seçersin.</p>",
           LOCATE, *_now(city, d or {})]
    for top in equation.type_list(equation.type_tree()):
        kids = top["kids"] or [top]
        out.append(f"<h2>{e(top['label'])}</h2><ul class=\"links\">" + "".join(
            f"<li><a href=\"{e(path(city, None, k['key']))}\">{e(k['label'])}</a></li>" for k in kids) + "</ul>")
    ds = tr_areas.districts(city)
    if ds:
        out.append(f"<h2>{e(city)} ilçeleri</h2><p class=\"muted\">" + e(", ".join(ds)) + "</p>")
    return f'<article id="ssr" class="ssr" data-city="{e(city)}">' + "".join(out) + "</article>"

