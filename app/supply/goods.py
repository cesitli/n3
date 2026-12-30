"""Katalogdaki tek tek urunler, sohbetten (Sozlesmeler 1.12): "kırmızı termos neden satışta değil", "termosu satıştan çek".

Urun adla bulunur; satista mi, fiyati, stogu, degilse nedeni kayittan yazilir. Saticinin cektigi urun katalog yenilense de
geri gelmez (config.off ve ilandaki supply.off), katalogun kalani satista kalir. Alis fiyati ve baglanti burada gorunmez."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app import supply
from app.places.tr import fold
from app.supply import rule
from app.supply.state import number

SHOWN = 12
ALL = 200                     # tek onayla en cok bu kadar urun
WAITING = {"live": "Yayına hazırlanıyor", "paused": "Kataloğun satışı duruyor", "setup": "Kataloğu henüz satışa çıkarmadın"}


def _words(q: str) -> list[str]:
    from app.agent.navigate import plain_words

    return plain_words(q)


def _match(items: list, words: list[str]) -> tuple[list, bool]:
    """(uyan urunler, tam uydu mu). Once adinda, markasinda ya da kodunda hepsi gecen; yoksa kategorisinde; o da yoksa en cok sozu tutan."""
    from app.agent.navigate import named

    if not words:
        return items, True

    def hits(text: str) -> int:
        t = fold(text)
        return sum(1 for w in words if w[:3] in t and named(w, t))
    n = [hits(f"{i.name} {i.brand} {i.sku}") for i in items]
    if (full := [i for i, k in zip(items, n, strict=True) if k == len(words)]):
        return full, True
    cats = {c: hits(c) for c in {i.cat for i in items}}
    if (full := [i for i in items if cats[i.cat] == len(words)]):
        return full, True
    n = [max(k, hits(f"{i.name} {i.brand} {i.sku} {i.cat}")) if cats[i.cat] else k for i, k in zip(items, n, strict=True)]
    top = max(n, default=0)
    return ([i for i, k in zip(items, n, strict=True) if k == top], False) if top and top * 2 >= len(words) else ([], False)


async def _feeds(conn: AsyncConnection, owner_id: UUID, job: UUID | None) -> list[dict]:
    if not await supply.installed(conn):
        return []
    cur = await conn.execute(f"""SELECT {supply.COLS} FROM core.supply_feeds WHERE owner_id = %s AND state IN ('setup', 'live', 'paused') AND snapshot IS NOT NULL
                                    AND (%s::uuid IS NULL OR intent_id = %s) ORDER BY created_at LIMIT 10""", (owner_id, job, job))
    return [supply.tidy(f) for f in await cur.fetchall()]


async def look(conn: AsyncConnection, owner_id: UUID, q: str = "", job: UUID | None = None, only: list[dict] | None = None) -> dict:
    """q: urunu anlatan soz (bos: hepsi). only: yalniz bu urunler [{job, sku}]. Donus: total, on (satistaki), off (cekilen), near (tam uymadi), rows ve
    toplu islem icin kimlikler."""
    words, found, near = _words(q), [], False
    pick = {(x["job"], x["sku"]) for x in only} if only is not None else None
    per = []
    for f in await _feeds(conn, owner_id, job):
        items = await supply.items_of(conn, f["id"])
        if pick is not None:
            per.append((f, [i for i in items if (str(f["intent_id"]), i.sku) in pick], True))
        else:
            per.append((f, *await asyncio.to_thread(_match, items, words)))
    sure = any(full and xs for _, xs, full in per)
    for f, xs, full in per:
        if full or not sure:           # bir katalogda tam uyan varken otekinin yakinlari yazilmaz
            near = near or bool(xs) and not full
            found += await _rows(conn, owner_id, f, xs)
    seen, rows = set(), []
    for r in sorted(found, key=lambda r: ({"on": 0, "off": 1}.get(r["state"], 2), len(r["name"]), r["name"])):
        if r["ad"] is None or r["ad"] not in seen:      # iki tedarikcisi olan urun bir kez gorunur
            rows.append(r)
            seen.add(r["ad"])
    ids = lambda s: [{"job": r["job"], "sku": r["sku"]} for r in rows if r["state"] == s]  # noqa: E731
    return {"total": len(rows), "on": ids("on"), "off": ids("off"), "near": near, "rows": [{k: v for k, v in r.items() if k != "ad" and v is not None} for r in rows[:SHOWN]]}


async def _rows(conn: AsyncConnection, owner_id: UUID, f: dict, items: list) -> list[dict]:
    if not items:
        return []
    cur = await conn.execute("""SELECT s.sku, n.id, n.attributes #>> '{supply,feed}' = %s AS ours, n.attributes #>> '{product,price,amount}' AS price,
                                       n.attributes #>> '{order,items,0,stock}' AS stock, n.attributes #>> '{photos,0}' AS photo, n.attributes #>> '{supply,off}' = 'true' AS off,
                                       n.status = 'active' AND (n.attributes ->> 'expires_at')::timestamptz > now() AS live
                                  FROM core.supply_sources s JOIN core.nodes n ON n.id = s.listing_id AND n.owner_id = %s
                                 WHERE s.feed_id = %s AND s.sku = ANY(%s)""", (str(f["id"]), owner_id, f["id"], [i.sku for i in items]))
    ads, cfg, st = {r["sku"]: r for r in await cur.fetchall()}, f["config"], f["stats"]
    bare, twins, out = set(st.get("bare") or []), {x["sku"] for x in st.get("twins") or []}, []
    for i in items:
        n = ads.get(i.sku)
        off = i.sku in (cfg.get("off") or {}) or bool(n and n["off"])
        price = int(float(n["price"])) if n and n["price"] else rule.price(i.buy, supply.rule_for(cfg, i.cat)) if f["state"] != "setup" else None
        if n and n["live"]:
            state, why = "on", f"Satışta · Stok {number(int(n['stock']))}" if n["stock"] is not None else "Satışta"
        elif off:
            state, why = "off", rule.WAIT["off"]
        else:
            k = supply.why_not(i, cfg, int(float(n["price"])) if n and n["price"] else None) or ("photo" if i.sku in bare else "twin" if i.sku in twins else None)
            state, why = "wait", rule.WAIT[k] if k else WAITING[f["state"]]
        out.append({"job": str(f["intent_id"]), "sku": i.sku, "name": supply.short_name(i.name) or i.sku, "state": state, "note": why, "ad": str(n["id"]) if n else None,
                    "href": f"/is/{n['id']}" if n and n["live"] else None, "photo": n["photo"] if n else None,
                    "price": f"{number(price)} TL" if price else None})
    return out


async def switch(conn: AsyncConnection, owner_id: UUID, items: list[dict], on: bool) -> int:
    """Urunleri satistan ceker ya da geri koyar; kac urunun degistigi doner. Birden cok tedarikcisi olan urun hepsinde birden degisir."""
    by: dict[str, list[str]] = defaultdict(list)
    for x in items[:ALL]:
        by[x["job"]].append(x["sku"])
    now = datetime.now(timezone.utc)
    ads: set[UUID] = set()
    for job, skus in by.items():
        cur = await conn.execute("""SELECT n.id FROM core.supply_sources s JOIN core.supply_feeds f ON f.id = s.feed_id JOIN core.nodes n ON n.id = s.listing_id
                                     WHERE f.intent_id = %s AND f.owner_id = %s AND f.state <> 'closed' AND s.sku = ANY(%s) AND n.owner_id = %s AND n.source = 'supply'
                                       AND CASE WHEN %s THEN f.config -> 'off' ? s.sku OR n.attributes #>> '{supply,off}' = 'true' ELSE n.status = 'active' END""",
                                 (job, owner_id, skus, owner_id, on))
        ads |= {r["id"] for r in await cur.fetchall()}
    if not ads:
        return 0
    cur = await conn.execute("""SELECT s.feed_id, f.intent_id, array_agg(s.sku) AS skus FROM core.supply_sources s JOIN core.supply_feeds f ON f.id = s.feed_id
                                 WHERE s.listing_id = ANY(%s) AND f.owner_id = %s AND f.state <> 'closed' GROUP BY 1, 2 ORDER BY 1""", (list(ads), owner_id))
    for r in await cur.fetchall():
        # Tek komutta degisir: arkada okunan katalogun ayari uzerine yazilmasin. Geri koyulan urun icin katalog hemen islenir
        await conn.execute("""UPDATE core.supply_feeds SET config = jsonb_set(config, '{off}', CASE WHEN %(on)s THEN coalesce(config -> 'off', '{}') - %(skus)s::text[]
                                                                                                   ELSE coalesce(config -> 'off', '{}') || %(new)s END),
                                     due_at = CASE WHEN %(on)s AND state = 'live' THEN %(now)s ELSE due_at END WHERE id = %(id)s""",
                           {"on": on, "skus": r["skus"], "new": Jsonb({s: 1 for s in r["skus"]}), "now": now, "id": r["feed_id"]})
        await supply.event(conn, owner_id, r["intent_id"], "supply_goods_on" if on else "supply_goods_off", {"count": len(r["skus"])})
    if on:
        await conn.execute("UPDATE core.nodes SET attributes = attributes #- '{supply,off}' WHERE id = ANY(%s) AND owner_id = %s", (list(ads), owner_id))
    else:
        await conn.execute("""UPDATE core.nodes SET status = 'archived', attributes = jsonb_set(attributes, '{supply,off}', 'true') WHERE id = ANY(%s) AND owner_id = %s""",
                           (list(ads), owner_id))
    return len(ads)
