"""Isletme dizini (Anayasa 13.13, SEO Asama 2): /<il>/<ilce>/<is-turu> sayfalari.

Yalniz sahibinin arama onayi verdigi, yayindaki, ozel nitelikli olmayan isletme sayfalarindan kurulur.
En az MIN_INDEX canli isletme yoksa sayfa acilir ama dizine girmez (bos sablon sayfa uretilmez); hic yoksa 404.
Organik siralama ucretli gorunurlukten bagimsizdir (17.4): once dogrulanmis yorumu olanlar, sonra en son guncellenen.
Rehberdeki uye olmayan isletmeler burada yer almaz. Model cagrilmaz.
"""
from __future__ import annotations

import json
from uuid import UUID

from psycopg import AsyncConnection

from app import catalog, seo
from app.agent.booking import open_attrs
from app.places import areas as tr_areas
from app.places.tr import IL, fold

MIN_INDEX = 3
MAX_ITEMS = 50

_LIVE = """kind = 'listing' AND visibility = 'public' AND status = 'active'
           AND attributes ->> 'kind' = %(kind)s AND attributes ->> 'search' = 'true'
           AND NOT attributes ? 'unlisted'
           AND (attributes ->> 'expires_at')::timestamptz > now()"""


def part(text: str | None) -> str:
    """Adres parcasi: "İlkadım" -> "ilkadim", "kuru_temizleme" -> "kuru-temizleme"."""
    return "-".join(fold((text or "").replace("_", " ")).split())


def path(city: str, district: str, type_key: str) -> str:
    return f"/{part(city)}/{part(district)}/{part(type_key)}"


def resolve(il: str, ilce: str, tur: str) -> tuple[str, str, catalog.Type] | None:
    """Adres parcalarini il, ilce ve katalog turune cevirir; uymayan adres None (404)."""
    city = next((c for c in IL.values() if part(c) == il), None)
    if city is None:
        return None
    district = next((d for d in tr_areas.districts(city) if part(d) == ilce), None)
    t = next((x for x in catalog.current().types.values() if part(x.key) == tur), None)
    if district is None or t is None:
        return None
    return city, district, t


async def listing_rows(conn: AsyncConnection, city: str, district: str, type_key: str) -> list[dict]:
    cur = await conn.execute(
        f"""SELECT id, name, attributes, updated_at FROM core.nodes
             WHERE {_LIVE} AND city = %(city)s AND district = %(district)s
               AND (attributes ->> 'type' = %(t)s OR attributes -> 'type_path' ? %(t)s)
             ORDER BY updated_at DESC LIMIT %(n)s""",
        {"kind": seo.BUSINESS, "city": city, "district": district, "t": type_key, "n": MAX_ITEMS})
    return [r for r in await cur.fetchall() if seo.indexable(r["attributes"])]


async def ratings(conn: AsyncConnection, ids: list[UUID]) -> dict[str, dict]:
    """Her sayfanin dogrulanmis yorum ozeti (013 yoksa bos)."""
    from app.agent import reviews

    out = {}
    for i in ids:
        if rv := await reviews.public(conn, i, limit=1):
            out[str(i)] = rv
    return out


async def nearby(conn: AsyncConnection, city: str, district: str, type_key: str) -> dict:
    """Ic baglantilar: ayni turde ilin diger ilceleri, ayni ilcede diger turler (yalniz en az bir canli sayfa)."""
    cur = await conn.execute(
        f"""SELECT district, attributes -> 'type_path' AS tp, attributes ->> 'type' AS t FROM core.nodes
             WHERE {_LIVE} AND city = %(city)s""", {"kind": seo.BUSINESS, "city": city})
    rows = await cur.fetchall()
    others: dict[str, int] = {}
    types: dict[str, int] = {}
    for r in rows:
        keys = {r["t"], *(r["tp"] or [])} - {None}
        if r["district"] != district and type_key in keys:
            others[r["district"]] = others.get(r["district"], 0) + 1
        if r["district"] == district:
            for k in keys - {type_key}:
                types[k] = types.get(k, 0) + 1
    return {
        "districts": [{"href": path(city, d, type_key), "label": d, "n": n}
                      for d, n in sorted(others.items(), key=lambda x: -x[1])[:12]],
        "types": [{"href": path(city, district, k), "label": t.label, "n": n}
                  for k, n in sorted(types.items(), key=lambda x: -x[1])[:12] if (t := catalog.get(k))],
    }


async def page_data(conn: AsyncConnection, city: str, district: str, t: catalog.Type) -> dict:
    rows = await listing_rows(conn, city, district, t.key)
    rv = await ratings(conn, [r["id"] for r in rows])
    items = []
    for r in rows:
        a = r["attributes"] or {}
        p = a.get("place") or {}
        offers = [o.get("name") for o in a.get("offerings") or [] if o.get("name")]
        items.append({"name": r["name"], "url": seo.url_for(r["id"], r["name"], a),
                      "path": seo.path_for(r["id"], r["name"], a),
                      "type_label": a.get("type_label"), "neighborhood": p.get("neighborhood"),
                      "offerings": offers[:4], "booking": "booking" in (open_attrs(a).get("capabilities") or []),
                      "rating": rv.get(str(r["id"]))})
    # dogrulanmis yorumu olanlar once (puan, sonra sayi); gerisi en son guncellenen sirasiyla kalir
    items.sort(key=lambda x: (x["rating"] is None, -(x["rating"] or {}).get("avg", 0), -(x["rating"] or {}).get("count", 0)))
    return {"city": city, "district": district, "type": t, "items": items,
            "path": path(city, district, t.key), "nearby": await nearby(conn, city, district, t.key)}


def title(d: dict) -> str:
    return seo._cut(f"{d['district']} {d['type'].label} – {d['city']}", seo.TITLE_MAX)


def description(d: dict) -> str:
    n = len(d["items"])
    names = ", ".join(x["name"] for x in d["items"][:3])
    book = sum(1 for x in d["items"] if x["booking"])
    return seo._cut(f"{d['district']} / {d['city']}: {n} {d['type'].local_label.lower()} sayfası, {names}. "
                    + (f"{book} tanesinden online randevu alabilirsin." if book else "Sayfalarından istek bırakabilirsin."),
                    seo.DESC_MAX)


def json_ld(d: dict) -> str:
    base = seo.base()
    data = [
        {"@context": "https://schema.org", "@type": "ItemList", "name": title(d),
         "itemListElement": [{"@type": "ListItem", "position": i + 1, "url": x["url"], "name": x["name"]}
                             for i, x in enumerate(d["items"])]},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Çeşitli İlanlar", "item": base + "/"},
            {"@type": "ListItem", "position": 2, "name": f"{d['district']} {d['type'].label}",
             "item": base + d["path"]}]},
    ]
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


async def sitemap_paths(conn: AsyncConnection) -> list[str]:
    """Dizine girebilecek dizin sayfalari (en az MIN_INDEX onayli canli isletme)."""
    cur = await conn.execute(
        f"""SELECT city, district, attributes FROM core.nodes
             WHERE {_LIVE} AND city IS NOT NULL AND district IS NOT NULL""", {"kind": seo.BUSINESS})
    counts: dict[tuple[str, str, str], int] = {}
    for r in await cur.fetchall():
        a = r["attributes"] or {}
        if not seo.indexable(a):
            continue
        for k in {a.get("type"), *(a.get("type_path") or [])} - {None}:
            counts[(r["city"], r["district"], k)] = counts.get((r["city"], r["district"], k), 0) + 1
    return sorted(path(c, d, k) for (c, d, k), n in counts.items() if n >= MIN_INDEX and catalog.get(k))


def render(d: dict) -> str:
    """Dizin sayfasinin duz HTML hali (metin kacislanir; yalniz site ici baglanti)."""
    from html import escape as e

    t = d["type"]
    out = [f"<h1>{e(d['district'])} {e(t.label)}</h1>",
           f"<p class=\"muted\">{e(d['city'])} · {len(d['items'])} işletme · yalnız sayfasını aramaya açmış işletmeler</p>",
           "<ul class=\"dir\">"]
    for x in d["items"]:
        sub = " · ".join(v for v in (x["type_label"], x["neighborhood"],
                                     f"{x['rating']['avg']:.1f}/5 ({x['rating']['count']} yorum)" if x["rating"] else None,
                                     "online randevu" if x["booking"] else None) if v)
        out.append(f"<li><a href=\"{e(x['path'])}\">{e(x['name'])}</a>"
                   + (f"<br><small>{e(sub)}</small>" if sub else "")
                   + (f"<br><small>{e(', '.join(x['offerings']))}</small>" if x["offerings"] else "") + "</li>")
    out.append("</ul>")
    out.append(f"<p><a href=\"/\">{e(t.label)} mı arıyorsun? Bir cümle yaz, tekliflerini senin için toplayayım.</a></p>")
    for key, head in (("districts", f"{d['city']} içinde diğer ilçeler"), ("types", f"{d['district']} içinde diğer işler")):
        if links := d["nearby"][key]:
            out.append(f"<h2>{e(head)}</h2><ul>" + "".join(
                f"<li><a href=\"{e(x['href'])}\">{e(x['label'])}</a></li>" for x in links) + "</ul>")
    return '<article id="ssr" class="ssr">' + "".join(out) + "</article>"
