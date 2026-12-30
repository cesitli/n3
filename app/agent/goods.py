"""Kisinin kendi urunleri (Sozlesmeler 1.9): "ürünlerim" ya da "termos ürünlerim" yazinca sohbete gelir.

Urun sayilan: yayindaki urun ilanlari (tedarikci katalogundan gelenler dahil) ve isletme sayfasinda satilan kalemler; yapilan
is (hizmet) urun degildir. Hangi tur oldugu burada yazmaz, kayitlardan ve katalogdan okunur."""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app import catalog, supply
from app.agent import find

SHOWN = 20
SORTS = {"pahali": "(attributes #>> '{product,price,amount}')::numeric DESC NULLS LAST", "ucuz": "(attributes #>> '{product,price,amount}')::numeric ASC NULLS LAST",
         "stok_az": "(attributes #>> '{order,items,0,stock}')::int ASC NULLS LAST"}
_MINE = """FROM core.nodes WHERE owner_id = %s AND kind = 'listing' AND status = 'active' AND (attributes ->> 'expires_at' IS NULL OR (attributes ->> 'expires_at')::timestamptz > now())"""
_GOODS = " AND attributes ? 'product' AND coalesce(attributes ->> 'side', 'supply') = 'supply'"


def _count(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _label(key: str | None) -> str:
    return t.label if (t := catalog.get(key)) else ""


async def _page_items(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Isletme sayfalarinda satilan kalemler; yapilan is oldugu bilinen kalem urun degildir."""
    from app.agent.booking import KIND, item_nature, kind_for

    out = []
    cur = await conn.execute(f"SELECT id, owner_id, name, attributes, created_at {_MINE} AND attributes ->> 'kind' = %s ORDER BY created_at DESC", (owner_id, KIND))
    for r in await cur.fetchall():
        a = r["attributes"]
        page = catalog.get(a.get("trade") or a.get("type"))
        goods = {n for o in a.get("offerings") or [] if (n := o.get("name")) and (
            not o["service"] if isinstance(o.get("service"), bool) else item_nature(n, kind_for(n), page) is False)}
        out += [_line(x) for x in find.records(r, owner_id) if x.name in goods]
    return out


def _line(r: find.Record, stock: int | None = None) -> dict:
    sub = " · ".join(filter(None, (f"Stok {_count(stock)}" if stock is not None else None, r.page or _label(r.type))))
    return {"href": f"/is/{r.id}", "label": r.name[:200], "sub": sub[:200] or None, "photo": r.photo, "price": (r.price_text or "Fiyat yazmıyor")[:60], "_type": _label(r.type)}


async def _lines(conn: AsyncConnection, rows: list[dict], owner_id: UUID) -> list[dict]:
    out = []
    for r in rows:
        items = ((r["attributes"] or {}).get("order") or {}).get("items") or []
        out += [_line(x, items[0].get("stock") if items else None) for x in find.records(r, owner_id)]
    return out


async def _catalogs(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Tedarikci kataloglari: yonetim ekranina baglanti ve o kataloğun ne durumda oldugu."""
    from app.agent.jobs import list_jobs

    if not await supply.installed(conn):
        return []
    cur = await conn.execute(f"SELECT attributes #>> '{{supply,job}}' AS job, count(*)::int AS n {_MINE} AND source = 'supply' GROUP BY 1", (owner_id,))
    live = {r["job"]: r["n"] for r in await cur.fetchall()}
    jobs = [j for j in await list_jobs(conn, owner_id, limit=200) if j.get("catalog")]
    return [{"href": "/is/" + j["intent_id"], "job": j["intent_id"], "label": j["title"][:200],
             "sub": f"{_count(n)} ürün satışta" if (n := live.get(j["intent_id"])) and not j.get("running") else j["status"][:200]} for j in jobs[:SHOWN]]


async def mine(conn: AsyncConnection, owner_id: UUID, words: tuple[str, ...] = (), text: str = "", sort: str | None = None) -> tuple[str, list[dict]] | None:
    """Donus: (yanit, bloklar). words verildiyse yalniz adinda ya da turunde gecenler; hic uyan yoksa None.
    text: serbest cumle ("satışa koyduğum termoslar hangileri"); hangi urunden soz ettigi kisinin urunlerinin adlarindan
    cikar, hicbiri gecmiyorsa hepsi gelir. sort: SORTS'tan biri; yoksa en yeniler basta."""
    from app.agent.navigate import folded, named, plain_words

    pages, rows, by = await _page_items(conn, owner_id), [], f"{SORTS[sort]}, created_at DESC, id" if sort in SORTS else "created_at DESC, id"
    if words or text:
        cur = await conn.execute(f"SELECT id, name, attributes ->> 'type' AS type {_MINE}{_GOODS} ORDER BY {by}", (owner_id,))
        rows = await cur.fetchall()
    about = {str(r["id"]): folded(f"{r['name']} {_label(r['type'])}") for r in rows} | {f"p{i}": folded(f"{x['label']} {x['_type']}") for i, x in enumerate(pages)}
    fits = lambda ws: [k for k, t in about.items() if all(named(w, t) for w in ws)]  # noqa: E731
    if text and not words:
        words = tuple(w for w in plain_words(text) if len(w) > 3 and fits((w,)))
        words = words if fits(words) else ()
    said_as = " ".join(w for w in text.split() if folded(w) in words) or " ".join(words)
    if words:
        have = set(fits(words))
        pages = [x for i, x in enumerate(pages) if f"p{i}" in have]
        ids = [r["id"] for r in rows if str(r["id"]) in have]
        total, ids = len(ids), ids[:SHOWN]
    else:
        total = (await (await conn.execute(f"SELECT count(*)::int AS n {_MINE}{_GOODS}", (owner_id,))).fetchone())["n"]
        cur = await conn.execute(f"SELECT id {_MINE}{_GOODS} ORDER BY {by} LIMIT %s", (owner_id, SHOWN))
        ids = [r["id"] for r in await cur.fetchall()]
    total += len(pages)
    if words and not total:
        return None
    cur = await conn.execute("SELECT id, owner_id, name, attributes, created_at FROM core.nodes WHERE id = ANY(%s) ORDER BY array_position(%s::uuid[], id)", (ids, ids))
    lines = [*pages, *await _lines(conn, await cur.fetchall(), owner_id)][:SHOWN]
    cats = [] if words else await _catalogs(conn, owner_id)
    if not total and not cats:
        return "", []
    wide = next((t.label for t in supply.product_types()), "")          # en genis tur ("Ürün") ornek olmaz
    said = f"“{said_as}” için satışta {_count(total)} ürünün var." if words else f"Satışta {_count(total)} ürünün var." if total else "Şu an satışta ürünün yok, kataloğun aşağıda."
    if total > len(lines):
        said += f" Burada {len(lines)} tanesi var."
        if not words and (t := next((x["_type"] for x in lines if x["_type"] and x["_type"] != wide), None)):
            said += f" Belli bir ürünü görmek için adıyla ya da türüyle yaz: “{t} ürünlerim”."
    items = [{k: v for k, v in x.items() if v and k != "_type"} for x in lines]
    return said, [*([{"type": "links", "id": "my_catalogs", "title": "Tedarikçi kataloğun" if len(cats) == 1 else "Tedarikçi katalogların", "items": cats}] if cats else []),
                  *([{"type": "links", "id": "my_goods", "title": "Bulduğum ürünler" if words else "Satıştaki ürünlerin", "items": items}] if items else [])]


async def held(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Kataloglar: her birinin su anki durumu (okunuyor, secim bekliyor, yayinda...), dosyadaki urun sayisi ve satista olmayanlar nedeniyle."""
    from app.supply import state

    if not await supply.installed(conn):
        return []
    cur = await conn.execute("SELECT intent_id::text AS i FROM core.supply_feeds WHERE owner_id = %s AND state <> 'closed' ORDER BY updated_at DESC LIMIT 10", (owner_id,))
    out = []
    for f in (await state.of(conn, owner_id, [r["i"] for r in await cur.fetchall()])).values():
        live, st = await state.on_sale(conn, owner_id, f["id"]) if f["state"] == "live" else None, f["stats"]
        out.append({"katalog": f["host"], "durum": state.say(f, live), **({"dosyadaki_urun": st["count"]} if st.get("count") else {}),
                    **({"satista_olmayan": {supply.rule.WAIT.get(k, k): n for k, n in (st.get("held") or {}).items()}} if f["state"] == "live" else {})})
    return out
