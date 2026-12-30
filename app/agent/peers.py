"""Pencerenin sag tarafi: acik kaydin urun ya da hizmetini verenler ve kendi yazdiklari fiyatlar.

Kaynak yalniz herkese acik olandir: aramaya acik sayfa ve ilanlar, isletmeler icin ayrica rehber. Fiyati model yazmaz, tahmin
etmez (17.1); yazmayanin fiyati bos kalir. Siralama koddadir ve odemeye bakmaz: once fiyatini yazanlar, sonra yakin olanlar.
Kayit bakanin kendisininse ya da turunde fiyat karsilastirilmiyorsa (107) liste bostur; talep kaydinin yaninda yalniz talepler durur.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app import catalog, directory
from app.agent import find
from app.agent.booking import KIND
from app.agent.flow import FlowError

MOST = 8        # sagda gosterilen en cok kayit
LINES = 2       # bir isletmeden gosterilen en cok kalem


async def _seen(conn: AsyncConnection, node_id: UUID) -> dict | None:
    cur = await conn.execute(
        """SELECT id, owner_id, name, city, district, attributes, created_at FROM core.nodes
            WHERE id = %s AND kind = 'listing' AND visibility = 'public' AND status = 'active'
              AND (attributes ->> 'expires_at')::timestamptz > now()""", (node_id,))
    return await cur.fetchone()


def _same(names: list[set[str]], head: list[str]) -> bool:
    """Ayni urun ya da hizmet mi: birinin adindaki butun sozcukler oburunde de geciyor ("Fön" ile "Fön ve şekillendirme")."""
    h = set(head)
    return any(n and h and (n <= h or h <= n) for n in names)


def _row(r: dict, names: list[set[str]], *, strict: bool) -> dict | None:
    """Kayit -> satir. strict: isletme, ancak ayni seyi kendi listesinde sunuyorsa girer (ilanin yaninda)."""
    a = r["attributes"] or {}
    biz = a.get("kind") == KIND
    recs = find.records({"owner_id": None, "created_at": None, **r})
    hits = [x for x in recs if _same(names, x.head)]
    if biz and strict and not hits:
        return None
    lines = [x for x in hits or recs if x.price_text][:LINES]
    area = (a.get("place") if biz else a.get("area")) or {}
    return {"listing_id": str(r["id"]), "name": r["name"], "label": a.get("type_label") if biz else None,
            "city": area.get("city"), "district": area.get("district"), "same": bool(hits),
            "lines": [{"name": x.name if biz else None, "price": x.price_text} for x in lines]}


async def _alike(conn: AsyncConnection, n: dict, side: str, type_key: str | None) -> list[dict]:
    """Konusu benzeyen ayni taraftan kayitlar; baska ildeki yalniz stokla satilan urunse girer."""
    from app import seo
    from app.agent.match import RANKED, like

    # Stokla satilan urun (tedarikci katalogu dahil) aramada herkese gorunur; arama motoru onayi (search_terms) burada aranmaz

    a = n["attributes"] or {}
    city = (a.get("area") or {}).get("city")
    out = []
    for x in await like(conn, a.get("topic") or n["name"], "supply" if side == "demand" else "demand", RANKED):
        b = x["attributes"] or {}
        t = b.get("type")
        kin = type_key and t and (t in catalog.path(type_key) or type_key in catalog.path(t))
        near = city and (b.get("area") or {}).get("city") == city
        if b.get("kind") != KIND and b.get("side") == side and kin and (find._in_stock(x) or near and seo.indexable(b)):
            out.append(x)
    return out


async def of(conn: AsyncConnection, node_id: UUID, asked: str | None = None, viewer: UUID | None = None) -> dict:
    """node_id: yayindaki kayit ya da rehberdeki isletme. Doner: {kind, items}; kind baslik icin (business | supply | demand)."""
    from app.places import guide

    n = await _seen(conn, node_id)
    place = None
    if n is None:
        try:
            place = await guide._node(conn, node_id)
        except FlowError:
            return {"kind": None, "items": []}
        know = (await guide.info(conn, [node_id])).get(str(node_id)) or {}
        if know.get("listing_id"):
            n = await _seen(conn, UUID(know["listing_id"]))
    if n is not None and viewer is not None and n["owner_id"] == viewer:
        return {"kind": None, "items": []}
    a = (n["attributes"] if n else None) or {}
    biz = place is not None or a.get("kind") == KIND
    side = "supply" if biz else a.get("side") or "supply"
    kind = "business" if biz else side
    t = guide.type_of(place, asked) if place else catalog.get(a.get("type") or "")
    if t is None or "price" in catalog.closed_in(t.key):
        return {"kind": kind, "items": []}
    where = place or (a.get("place") if biz else a.get("area")) or {}
    city, district = where.get("city"), where.get("district")
    names = [set(x.head) for x in find.records(n)] if n else []

    rows: list[dict] = []
    if city:
        if side == "supply":
            rows += [y for r in await directory.listing_rows(conn, city, None, t.key) if (y := _row(r, names, strict=not biz))]
        rows += [_row(r, names, strict=False) for r in await directory.post_nodes(conn, city, t.key) if (r["attributes"] or {}).get("side") == side]
    if not biz:
        rows += [_row(r, names, strict=False) for r in await _alike(conn, n, side, t.key)]
    skip = {str(n["id"])} if n else set()
    if viewer is not None and rows:
        cur = await conn.execute("SELECT id FROM core.nodes WHERE owner_id = %s AND id = ANY(%s::uuid[])", (viewer, [x["listing_id"] for x in rows]))
        skip |= {str(r["id"]) for r in await cur.fetchall()}
    items = [x for x in {x["listing_id"]: x for x in rows}.values() if x["listing_id"] not in skip]
    items.sort(key=lambda x: (not x["lines"], not x["same"], x["city"] != city, x["district"] != district))
    items = items[:MOST]
    stars = await directory.ratings(conn, [UUID(x["listing_id"]) for x in items]) if side == "supply" else {}
    for x in items:
        if rv := stars.get(x["listing_id"]):
            x["rating"] = {"avg": rv["avg"], "count": rv["count"]}
    if biz and city and len(items) < MOST:      # yer kalirsa rehberdekiler: fiyatlari yok, sorulabilir
        have = {x["listing_id"] for x in items} | skip
        for g in (await directory.guide_rows(conn, city, district, t)):
            if len(items) >= MOST:
                break
            if g["id"] != str(node_id) and g["listing_id"] not in have:
                items.append({"place": g["id"], "name": g["name"], "label": g["label"], "city": g["city"], "district": g["district"],
                              "lines": [], **({"rating": g["rating"]} if g["rating"] else {})})
    for x in items:
        x.pop("same", None)
    return {"kind": kind, "type": t.key, "items": items}


