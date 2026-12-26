"""Tedarikci kataloglarini okuyan ve urunleri ilana ceviren arka plan gorevi (116).

  python -m app.supply.worker     # 10 dakikada bir (systemd timer / cron); ayni anda iki kopya zarar vermez

Yayindaki katalog saatte bir okunur, yalniz degisen urun yazilir. Parcalardan biri okunamazsa hicbir sey degismez; urunun
suresi son okumadan 24 saat sonra bittigi icin uzun sure okunamayan katalog kendiliginden satistan cekilir (13.19 d).
Yeni baglantiyi yapistiran ve katalogu onaylayan kisi beklemesin diye ayni is istekten sonra da baslatilir (kick).
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg.types.json import Jsonb

from app import actions, catalog, images, seo, supply
from app.config import get_settings
from app.db.pool import anon_tx, close_pool, owner_tx
from app.llm.redact import redact
from app.places.tr import fold
from app.supply import feed, rule, types
from app.supply.feed import FeedError, Item

log = logging.getLogger("n3.supply")

EVERY = timedelta(minutes=60)
FRESH = timedelta(hours=24)            # son okumadan sonra urunun yayinda kalabilecegi sure (13.19 d)
RENEW = timedelta(hours=20)            # suresi bundan az kalan urunun suresi uzatilir (her saat butun urunler yazilmasin)
RETRY = timedelta(minutes=10)
DROP = 0.5                             # urun sayisi bu oranin altina inerse uygulanmaz, saticiya sorulur
PHOTOS, SIDE = 3, 1200
SPENT = 480.0                          # bir calismada bu kadar saniye; kalani sonraki calisma yazar
AT_ONCE = 6


# ---------------------------------------------------------------------------
# Resim
# ---------------------------------------------------------------------------
def shrink(data: bytes) -> bytes:
    """Tedarikcinin resmi: yonu duzeltilir, kucultulur, ust verisiz JPEG olur."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as im:
        if im.width * im.height > 60_000_000:
            raise ValueError("resim cok buyuk")
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            ground = Image.new("RGB", im.size, "white")
            ground.paste(im, mask=im.getchannel("A"))
            im = ground
        im = im.convert("RGB")
        im.thumbnail((SIDE, SIDE))
        for q in (84, 72, 58):
            out = io.BytesIO()
            im.save(out, "JPEG", quality=q, progressive=False)
            if out.tell() <= images.MAX_BYTES:
                return images.clean_jpeg(out.getvalue())
    raise ValueError("resim kucultulemedi")


async def _photos(urls: list[str], gate: asyncio.Semaphore) -> list[bytes]:
    out = []
    for u in urls:
        if len(out) >= PHOTOS:
            break
        try:
            async with gate:
                body = await feed.fetch(u, feed.MAX_IMAGE, 25.0)
            out.append(await asyncio.to_thread(shrink, body))
        except (FeedError, ValueError, OSError, SyntaxError) as e:      # bozuk resim: sonraki denenir
            log.info("urun resmi alinamadi: %s", e)
    return out


# ---------------------------------------------------------------------------
# Urun -> ilan
# ---------------------------------------------------------------------------
def attributes(it: Item, cfg: dict, base: dict, photos: list[str], stock: int) -> tuple[str, dict]:
    """Yayindaki kayit: kisinin kendi actigi urun ilaniyla ayni yoldan (match.preview) kurulur; ad ve attributes."""
    from app.agent import match

    r0, name = supply.rule_of(cfg), supply.short_name(it.name)
    kind, tl = supply.listing_kind(), rule.price(it.buy, r0)
    q = actions.money_question(kind)
    answers = [{"id": q["id"], "label": q.get("short") or q["label"], "value": f"{tl:,} TL".replace(",", "."), "raw": tl, "shared": True}]
    if it.brand and fold(it.brand) not in fold(name):
        answers.append({"id": "marka", "label": "Marka", "value": it.brand, "shared": True})
    r = {**base, "kind": kind, "photos": photos, "constraints": {
        "route": kind, "type": cfg["categories"][it.cat], "matrix": {"object": name, "action": (actions.get(kind).words or ("",))[0]},
        "product": {"own": name}, "answers": answers,
        "order": {"on": True, "stock": stock, "delivery": cfg["delivery"], "ship_days": cfg.get("ship_days", 3), "exempt": cfg.get("exempt")}}}
    pv = match.preview(r)
    if opts := rule.options_of(it, r0):
        pv["product"]["options"] = [{"id": "secenek", "label": "Seçenek", "values": [o[0] for o in opts][:40]}]
    text = feed.plain(it.text, feed.TEXT)
    if text and not seo.LINKISH.search(text) and redact(text) == text and fold(text) != fold(name):
        pv["text"] = text
    return pv["title"], match._listing_attrs(r, pv)


def _ref(feed_id: UUID, sku: str) -> str:
    return f"{feed_id}:{hashlib.sha256(sku.encode()).hexdigest()[:24]}"


def _sig(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:20]


async def _read(owner: UUID, f: dict) -> bool:
    """Dosyayi okur ve kopyasini yazar. Donus: urunler uygulanabilir mi."""
    async with owner_tx(owner) as conn:
        urls = await supply.links(conn, f["id"])
    cfg, st = dict(f["config"]), dict(f["stats"])
    chosen = {k: v for k, v in (cfg.get("map") or {}).items() if v}
    m, fields, got, bad = {}, [], {}, 0

    def work(part: bytes) -> int:
        """Alanlar ilk parcadan taninir. Ayni stok kodu iki parcada varsa ilki kalir. Donus: okunamayan satir."""
        nonlocal m, fields
        els = feed.parse(part)
        if not fields:
            found, fields = feed.suggest(els)
            m = {**found, **chosen}
        if any(k not in m for k in feed.NEED):
            return len(els)
        xs, n = feed.items(els, m)
        for x in xs:
            if len(got) < feed.MAX_ITEMS:
                got.setdefault(x.sku, x)
        return n
    for u in urls:                         # sirayla: bellekte tek parca durur. Biri okunamazsa hicbiri uygulanmaz
        bad += await asyncio.to_thread(work, await feed.fetch(u))
    items = list(got.values())
    was, now = st.get("count") or 0, len(items)
    if not items and f["state"] == "live":
        raise FeedError("Dosyada okunabilen ürün kalmadı.")
    st |= {"bad": bad, "fields": fields}
    if f["state"] == "live" and now < was * DROP and not cfg.pop("drop_ok", False):
        st["drop"] = {"was": was, "now": now}
        async with owner_tx(owner) as conn:
            await conn.execute("UPDATE core.supply_feeds SET stats = %s, error = NULL, due_at = %s WHERE id = %s", (Jsonb(st), datetime.now(timezone.utc) + EVERY, f["id"]))
        return False
    st.pop("drop", None)
    st["count"] = now
    cfg["map"] = m
    cfg.pop("drop_ok", None)
    st["types"] = await types.match(owner, f["intent_id"], [c for c, _ in Counter(i.cat for i in items).most_common(supply.MAX_CATS)], st.get("types") or {})
    async with owner_tx(owner) as conn:
        await conn.execute("""UPDATE core.supply_feeds SET config = (config || %s::jsonb) - 'drop_ok', stats = %s, snapshot = %s, read_at = now(), error = NULL,
                                     state = CASE state WHEN 'reading' THEN 'setup' ELSE state END, due_at = CASE state WHEN 'live' THEN due_at END WHERE id = %s""",
                           (Jsonb({"map": m}), Jsonb(st), supply.pack(items), f["id"]))
        await conn.execute("UPDATE core.intents SET phase = %s WHERE id = %s AND owner_id = %s AND phase = %s", (supply.READY, f["intent_id"], owner, supply.SETUP))
    return True


async def _taken(conn, owner: UUID, intent_id: UUID, listing: UUID | None = None) -> dict[UUID, int]:
    """Odenmis ama tedarikciye daha iletilmemis adetler: dosyadaki stoktan duser."""
    cur = await conn.execute("""SELECT o.listing_id, sum((i ->> 'qty')::int)::int AS n FROM core.shop_orders o, jsonb_array_elements(o.items) i
                                 WHERE o.owner_id = %s AND o.owner_intent_id = %s AND o.status = 'accepted' AND NOT o.supply ? 'sent_at'
                                   AND o.shipment IS NULL AND (%s::uuid IS NULL OR o.listing_id = %s) GROUP BY 1""", (owner, intent_id, listing, listing))
    return {r["listing_id"]: r["n"] for r in await cur.fetchall()}


async def _apply(owner: UUID, feed_id: UUID, deadline: float) -> bool:
    """Katalogu yayindaki kayitlara isler. Donus: hepsi bitti mi (kalani sonraki calisma)."""
    async with owner_tx(owner) as conn:
        f = supply.tidy(await (await conn.execute(f"SELECT {supply.COLS} FROM core.supply_feeds WHERE id = %s", (feed_id,))).fetchone())
        items = await supply.items_of(conn, feed_id)
        cur = await conn.execute("""SELECT id, source_ref, status, attributes -> 'supply' AS s, attributes -> 'photos' AS photos,
                                           (attributes #>> '{product,price,amount}')::numeric::int AS price, (attributes ->> 'expires_at')::timestamptz AS until
                                      FROM core.nodes WHERE owner_id = %s AND kind = 'listing' AND source = 'supply' AND attributes #>> '{supply,feed}' = %s""",
                                 (owner, str(feed_id)))
        have = {n["source_ref"]: n for n in await cur.fetchall()}
        base = await (await conn.execute("""SELECT i.id, i.role_edge_id, i.goal_summary, i.phase, r.name AS role_name, r.attributes ->> 'label' AS role_label, false AS role_sensitive
                                              FROM core.intents i LEFT JOIN core.edges e ON e.id = i.role_edge_id LEFT JOIN core.nodes r ON r.id = e.target_id
                                             WHERE i.id = %s""", (f["intent_id"],))).fetchone()
        taken = await _taken(conn, owner, f["intent_id"])
        for t in set((f["config"].get("categories") or {}).values()):
            await catalog.fetch(conn, t)
    if f["state"] != "live" or not f["read_at"]:
        return True
    cfg, until = f["config"], f["read_at"] + FRESH
    r0, room = supply.rule_of(cfg), get_settings().supply_max_items
    held, jump, todo, keep = Counter(), [], [], set()

    def plan() -> None:
        # Yayinda olan once: sinir dolunca var olan urun yerinde kalir
        for it in sorted(items, key=lambda i: _live(have.get(_ref(feed_id, i.sku))) is None):
            ref = _ref(feed_id, it.sku)
            n = have.get(ref)
            why = supply.why_not(it, cfg, n["price"] if n else None)
            if why is None and len(keep) >= room:
                why = "limit"
            if why is None:
                stock = rule.stock_of(it, r0) - (taken.get(n["id"], 0) if n else 0)
                why = None if stock > 0 else "stock"
            if why:
                if why != "category":
                    held[why] += 1
                if why == "jump" and len(jump) < 20:
                    jump.append({"name": it.name[:80], "was": n["price"], "now": rule.price(it.buy, r0)})
                continue
            keep.add(ref)
            imgs = _sig(it.images)
            sig = _sig(it.row(), cfg["rule"], cfg["categories"][it.cat], cfg["delivery"], cfg.get("ship_days"), cfg.get("exempt"), stock)
            if not n or n["status"] != "active" or n["s"].get("sig") != sig:
                todo.append((ref, it, n, stock, imgs, sig))
    await asyncio.to_thread(plan)          # on binlerce urun: istekleri bekletmesin
    gone = [n["id"] for ref, n in have.items() if ref not in keep and n["status"] == "active"]
    async with owner_tx(owner) as conn:
        if gone:
            await conn.execute("UPDATE core.nodes SET status = 'archived' WHERE id = ANY(%s) AND owner_id = %s", (gone, owner))
        await conn.execute("""UPDATE core.nodes SET attributes = jsonb_set(attributes, '{expires_at}', to_jsonb(%s::text)) WHERE owner_id = %s AND kind = 'listing' AND source = 'supply'
                                 AND attributes #>> '{supply,feed}' = %s AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz < now() + %s""",
                           (until.isoformat(), owner, str(feed_id), RENEW))
    gate, done = asyncio.Semaphore(AT_ONCE), True

    async def one(ref: str, it: Item, n: dict | None, stock: int, imgs: str, sig: str) -> str | None:
        fresh = None if n and n["photos"] and n["s"].get("imgs") == imgs else await _photos(it.images, gate)
        if fresh == [] and not (n and n["photos"]):
            return "photo"
        async with owner_tx(owner) as conn:
            alive = await (await conn.execute("SELECT 1 FROM core.supply_feeds WHERE id = %s AND state = 'live' FOR SHARE", (feed_id,))).fetchone()
            if not alive:                  # bu arada durduruldu ya da kapatildi
                return None
            if n:                          # bu arada odenen siparis stogu dusurmus olabilir: kayit kilitlenip yeniden sayilir
                await conn.execute("SELECT 1 FROM core.nodes WHERE id = %s FOR UPDATE", (n["id"],))
                stock = max(0, min(stock, rule.stock_of(it, r0) - (await _taken(conn, owner, f["intent_id"], n["id"])).get(n["id"], 0)))
            ids = list((n or {}).get("photos") or []) if not fresh else \
                [str((await (await conn.execute("SELECT core.supply_photo_add(%s, %s) AS id", (feed_id, b))).fetchone())["id"]) for b in fresh]
            title, attrs = attributes(it, cfg, base, list(dict.fromkeys(ids)), stock)
            attrs |= {"expires_at": until.isoformat(), "supply": {"feed": str(feed_id), "job": str(f["intent_id"]), "sku": it.sku, "imgs": imgs, "sig": sig}}
            await conn.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, attributes)
                                  VALUES (%s, 'listing', %s, 'public', 'active', 'supply', %s, %s)
                                  ON CONFLICT (source, source_ref) WHERE source_ref IS NOT NULL
                                  DO UPDATE SET name = EXCLUDED.name, status = 'active', attributes = EXCLUDED.attributes""", (owner, title, ref, Jsonb(attrs)))
        return None

    for i in range(0, len(todo), 24):
        if time.monotonic() > deadline:
            done = False
            break
        for why in await asyncio.gather(*(one(*x) for x in todo[i:i + 24])):
            if why:
                held[why] += 1
    async with owner_tx(owner) as conn:
        await conn.execute("SELECT core.supply_photos_sweep(%s)", (feed_id,))
        known = set(cfg.get("categories") or {})
        fresh = [c for c in dict.fromkeys(i.cat for i in items) if c not in known and c not in set(cfg.get("seen_cats") or [])] if cfg.get("seen_cats") is not None else []
        extra = {} if cfg.get("seen_cats") is not None else {"seen_cats": list(dict.fromkeys(i.cat for i in items))[:supply.MAX_CATS]}
        await conn.execute("UPDATE core.supply_feeds SET stats = stats || %s::jsonb, config = (config - %s::text[]) || %s::jsonb WHERE id = %s",
                           (Jsonb({"held": dict(held), "jump": jump, "new_cats": fresh[:20]}), ["agreed"] if done else [], Jsonb(extra), feed_id))
        await conn.execute("UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, now() + make_interval(days => %s)) WHERE id = %s AND owner_id = %s",
                           (supply.TTL_DAYS, f["intent_id"], owner))
    return done


def _live(n: dict | None) -> bool | None:
    return True if n and n["status"] == "active" else None


async def step(feed_id: UUID, owner: UUID, deadline: float) -> None:
    """Alinmis (kilitli) bir katalogun sirasi: gerekiyorsa oku, yayindaysa uygula, kilidi birak."""
    err, due, had = None, None, None
    try:
        async with owner_tx(owner) as conn:
            f = await (await conn.execute(f"SELECT {supply.COLS} FROM core.supply_feeds WHERE id = %s", (feed_id,))).fetchone()
        now, ok, had = datetime.now(timezone.utc), True, f["due_at"]
        if f["read_at"] is None or f["state"] != "live" or now - f["read_at"] > EVERY - timedelta(minutes=5):
            ok = await _read(owner, f)
        if f["state"] == "live":
            due = datetime.now(timezone.utc) + EVERY
            if ok and not await _apply(owner, feed_id, deadline):
                due = datetime.now(timezone.utc)
    except FeedError as e:
        err = str(e)
        due = datetime.now(timezone.utc) + RETRY
        log.info("katalog okunamadi %s: %s", feed_id, e)
    except Exception:
        log.exception("katalog islenemedi %s", feed_id)
        err, due = "Katalog şu an işlenemedi. Biraz sonra kendiliğinden yeniden denenecek.", datetime.now(timezone.utc) + RETRY
    async with owner_tx(owner) as conn:
        await conn.execute("""UPDATE core.supply_feeds SET locked_at = NULL, error = %s, due_at = CASE WHEN due_at IS NOT DISTINCT FROM %s THEN %s ELSE due_at END
                               WHERE id = %s AND state <> 'closed'""", (err, had, due, feed_id))      # bu arada satici bir sey degistirdiyse onun sirasi gecerli


async def run(feed_id: UUID | None = None, seconds: float = SPENT) -> int:
    """Sirasi gelen kataloglar; feed_id verilirse yalniz o."""
    deadline, n = time.monotonic() + seconds, 0
    while time.monotonic() < deadline:
        async with anon_tx() as conn:
            c = await (await conn.execute("SELECT * FROM core.supply_claim(%s)", (feed_id,))).fetchone()
        if c is None:
            break
        await step(c["id"], c["owner_id"], deadline)
        n += 1
    return n


_running: set[asyncio.Task] = set()


def kick(feed_id: UUID) -> None:
    """Istek bitince hemen basla; surec kapanirsa zamanli gorev kaldigi yerden surdurur."""
    t = asyncio.create_task(run(feed_id))
    _running.add(t)
    t.add_done_callback(_running.discard)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        async with anon_tx() as conn:
            if not await supply.installed(conn):
                return
            await catalog.refresh(conn)
            await actions.refresh(conn)
        log.info("katalog gorevi: %s", await run())
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(main())
