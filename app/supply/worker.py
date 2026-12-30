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
import os
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import errors
from psycopg.types.json import Jsonb

from app import actions, catalog, images, seo, supply
from app.config import get_settings
from app.db.pool import anon_tx, close_pool, owner_tx
from app.llm.redact import redact
from app.places.tr import fold
from app.supply import feed, gates, rule, same, send, state, texts, types
from app.supply.feed import FeedError, Item

log = logging.getLogger("n3.supply")

EVERY = timedelta(minutes=60)
FRESH = timedelta(hours=24)            # son okumadan sonra urunun yayinda kalabilecegi sure (13.19 d)
RENEW = timedelta(hours=20)            # suresi bundan az kalan urunun suresi uzatilir (her saat butun urunler yazilmasin)
RETRY = timedelta(minutes=10)
DROP = 0.5                             # urun sayisi bu oranin altina inerse uygulanmaz, saticiya sorulur
PHOTOS, SIDE = 3, 1200
SPENT = 480.0                          # bir calismada bu kadar saniye; kalani sonraki calisma yazar
HARD = 1080.0                          # bir katalogun sirasi en cok bu kadar surer; kilidin 20 dakikasindan (supply_claim) kisa olmali
SWEEP = "60s"                          # resim temizliginin siniri
AT_ONCE = 6
BROKEN = 25                            # bir calismada tek tek atlanabilen urun
STEP = 500                             # suresi bir islemde uzatilan ilan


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
def attributes(it: Item, cfg: dict, base: dict, photos: list[str], stock: int, kind_of: str | None = None,
               own: tuple[str, bool] | None = None) -> tuple[str, dict]:
    """Yayindaki kayit: kisinin kendi actigi urun ilaniyla ayni yoldan (match.preview) kurulur; ad ve attributes.
    kind_of: turu once baska tedarikciyle belirlenmis ilan (yoksa bu katalogdaki secim).
    own: saticinin onayladigi metin ve o metinle arama motorlarina acilir mi (13.19 f)."""
    from app.agent import match

    r0, name = supply.rule_for(cfg, it.cat), supply.short_name(it.name)
    kind, tl = supply.listing_kind(), rule.price(it.buy, r0)
    q = actions.money_question(kind)
    answers = [{"id": q["id"], "label": q.get("short") or q["label"], "value": f"{tl:,} TL".replace(",", "."), "raw": tl, "shared": True}]
    if it.brand and fold(it.brand) not in fold(name):
        answers.append({"id": "marka", "label": "Marka", "value": it.brand, "shared": True})
    r = {**base, "kind": kind, "photos": photos, "constraints": {
        "route": kind, "type": kind_of or cfg["categories"][it.cat], "matrix": {"object": name, "action": (actions.get(kind).words or ("",))[0]},
        "product": {"own": name}, "answers": answers,
        "order": {"on": True, "stock": stock, "delivery": cfg["delivery"], "ship_days": cfg.get("ship_days", 3), "exempt": cfg.get("exempt")}}}
    pv = match.preview(r)
    if opts := rule.options_of(it, r0):
        pv["product"]["options"] = [{"id": "secenek", "label": "Seçenek", "values": [o[0] for o in opts][:40]}]
    text = feed.plain(it.text, feed.TEXT)
    if text and not seo.LINKISH.search(text) and redact(text) == text and fold(text) != fold(name):
        pv["text"] = text
    if own:
        pv["text"] = own[0]
    return pv["title"], match._listing_attrs(r, pv, match.TERMS_VERSION if own and own[1] else None)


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
    private = gates.own_codes(f["host"])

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
            if private:
                x.gtin = ""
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


async def _sources(conn, owner: UUID, feed_id: UUID) -> list[dict]:
    """Saticinin butun katalog ilanlari, her tedarikcisiyle ayri satir. ok: o tedarikciden su an satilabilir."""
    cur = await conn.execute("""SELECT s.feed_id, s.sku, s.gtin, s.cost, s.stock, n.id, n.name, n.status, n.attributes -> 'supply' AS s, n.attributes -> 'photos' AS photos,
                                       (n.attributes #>> '{product,price,amount}')::numeric::int AS price,
                                       s.feed_id <> %s AND f.state = 'live' AND f.read_at > now() - %s AND s.stock > 0 AS ok
                                  FROM core.supply_sources s JOIN core.supply_feeds f ON f.id = s.feed_id JOIN core.nodes n ON n.id = s.listing_id
                                 WHERE f.owner_id = %s AND f.state <> 'closed'""", (feed_id, FRESH, owner))
    return await cur.fetchall()


async def _source_save(conn, feed_id: UUID, *lines: dict) -> None:
    async with conn.cursor() as cur:       # binlerce satir tek gidiste
        await cur.executemany("""INSERT INTO core.supply_sources (feed_id, sku, listing_id, gtin, buy, cost, stock, read_at)
                                 VALUES (%(f)s, %(sku)s, %(id)s, %(gtin)s, %(buy)s, %(cost)s, %(stock)s, %(at)s)
                                 ON CONFLICT (feed_id, sku) DO UPDATE SET listing_id = EXCLUDED.listing_id, gtin = EXCLUDED.gtin, buy = EXCLUDED.buy, cost = EXCLUDED.cost,
                                                                          stock = EXCLUDED.stock, read_at = EXCLUDED.read_at""", [{"f": feed_id, **x} for x in lines])


async def _apply(owner: UUID, feed_id: UUID, deadline: float) -> tuple[bool, set[UUID]]:
    """Katalogu yayindaki kayitlara isler. Donus: hepsi bitti mi (kalani sonraki calisma) ve sirasi one alinan kataloglar.

    Bir urunun birden cok tedarikcisi olabilir (13.19 k): ilan tektir, stogu olan en ucuz tedarikci satar. Bu katalog her
    urununde kendi satirini gunceller; ilani yalniz satan kendisiyse yazar, degilse satan katalogun sirasini one alir."""
    async with owner_tx(owner) as conn:
        f = supply.tidy(await (await conn.execute(f"SELECT {supply.COLS} FROM core.supply_feeds WHERE id = %s", (feed_id,))).fetchone())
        items = await supply.items_of(conn, feed_id)
        rows = await _sources(conn, owner, feed_id)
        base = await (await conn.execute("""SELECT i.id, i.role_edge_id, i.goal_summary, i.phase, r.name AS role_name, r.attributes ->> 'label' AS role_label, false AS role_sensitive
                                              FROM core.intents i LEFT JOIN core.edges e ON e.id = i.role_edge_id LEFT JOIN core.nodes r ON r.id = e.target_id
                                             WHERE i.id = %s""", (f["intent_id"],))).fetchone()
        taken = await _taken(conn, owner, f["intent_id"])
        written = await texts.approved(conn, owner)
        for t in set((f["config"].get("categories") or {}).values()):
            await catalog.fetch(conn, t)
    if f["state"] != "live" or not f["read_at"]:
        return True, set()
    cfg, until = f["config"], f["read_at"] + FRESH
    r0, room = supply.rule_of(cfg), get_settings().supply_max_items
    own = cfg.get("percents") or {}
    held, jump, thin, todo, keep, poke = Counter(), [], [], [], set(), set()
    ads = {r["id"]: r for r in rows}                                  # ilan
    mine = {r["sku"]: r["id"] for r in rows if r["feed_id"] == feed_id}
    rivals: dict[UUID, list[dict]] = {}
    for r in rows:
        if r["ok"]:
            rivals.setdefault(r["id"], []).append(r)
    known = set(mine.values())
    codes = {r["gtin"]: r["id"] for r in rows if r["gtin"] and r["id"] not in known}
    # Kendi kodunu barkod alanina yazan tedarikci: ilandaki barkod yalniz oteki tedarikcininki olabilir
    others = {r["id"]: r["gtin"] for r in rows if r["gtin"] and r["feed_id"] != feed_id} if gates.own_codes(f["host"]) else None
    names = same.Names({r["id"]: r["name"] for r in rows if r["id"] not in known and r["status"] == "active"})
    said, apart = {k: UUID(v) for k, v in (cfg.get("same") or {}).items()}, set(cfg.get("not_same") or [])
    lines: dict[str, dict] = {}
    twins: list[dict] = []
    mine_now = lambda n: bool(n) and n["s"].get("feed") == str(feed_id)  # noqa: E731

    def plan() -> None:
        many = Counter(i.gtin for i in items if i.gtin)               # ayni barkod dosyada iki urunde: ayirt etmez
        used = set(known)
        # Yayinda olan once: sinir dolunca var olan urun yerinde kalir
        for it in sorted(items, key=lambda i: _live(ads.get(mine.get(i.sku))) is None):
            code = it.gtin if it.gtin and many[it.gtin] == 1 else None
            lid = mine.get(it.sku) or next((x for x in (codes.get(code) if code else None, said.get(it.sku)) if x in ads and x not in used), None)
            n = ads.get(lid)
            mine_ = mine_now(n)
            why = supply.why_not(it, cfg, n["price"] if mine_ else None)
            if why != "category" and n and n["s"].get("off"):      # cektigi urun baska tedarikciden de geri gelmez
                why = "off"
            if why is None and len(keep) >= room:
                why = "limit"
            if why is None:
                stock = rule.stock_of(it, r0) - (taken.get(n["id"], 0) if n else 0)
                why = None if stock > 0 else "stock"
            line = {"sku": it.sku, "id": lid, "gtin": code, "buy": it.buy, "cost": rule.cost(it.buy, r0), "stock": 0 if why else stock, "at": f["read_at"]}
            if why is None and n is None and it.sku not in apart and (hit := names.near(supply.short_name(it.name), used)):
                other = ads[hit[0]]
                twins.append({"sku": it.sku, "name": supply.short_name(it.name), "with": str(hit[0]), "with_name": other["name"], "score": round(hit[1], 2), "img": it.images[:1]})
                if hit[1] >= same.SURE:
                    why = "twin"
            if lid and why != "category":
                used.add(lid)
                lines[it.sku] = line
            if why:
                if why != "category":
                    held[why] += 1
                if why == "jump" and len(jump) < 20:
                    jump.append({"name": it.name[:80], "was": n["price"], "now": rule.price(it.buy, supply.rule_for(cfg, it.cat))})
                if why == "thin":
                    thin.append(it)
                continue
            keep.add(it.sku)
            if better := [r for r in rivals.get(lid, []) if r["cost"] is not None and (r["cost"] < line["cost"] or not mine_ and r["cost"] == line["cost"])]:
                best = min(better, key=lambda r: r["cost"])
                if best["s"].get("feed") != str(best["feed_id"]) or best["status"] != "active":
                    poke.add(best["feed_id"])
                continue
            imgs = _sig(it.images)
            sig = _sig(it.row(), {**cfg["rule"], **({"percent": own[it.cat]} if it.cat in own else {})}, cfg["categories"][it.cat], cfg["delivery"], cfg.get("ship_days"), cfg.get("exempt"), stock, *([written[lid]] if lid in written else []))
            if not n or n["status"] != "active" or n["s"].get("sig") != sig or not n["photos"]:
                todo.append((it, n, line, imgs, sig))
    await asyncio.to_thread(plan)          # on binlerce urun: istekleri bekletmesin
    twins, look = await _look(owner, f, twins, ads)
    if look:                               # adi az, resmi cok benzeyen: satici bakana kadar yayina girmez
        todo = [x for x in todo if x[0].sku not in look]
        keep -= look
        held["twin"] += len(look)
    gone = [n for sku, n in ((k, ads[v]) for k, v in mine.items()) if mine_now(n) and sku not in keep and n["status"] == "active"]
    poke |= {r["feed_id"] for n in gone for r in rivals.get(n["id"], [])}
    async with owner_tx(owner) as conn:
        if gone:
            await conn.execute("UPDATE core.nodes SET status = 'archived' WHERE id = ANY(%s) AND owner_id = %s", ([n["id"] for n in gone], owner))
        await conn.execute("UPDATE core.supply_sources SET stock = 0 WHERE feed_id = %s AND NOT sku = ANY(%s)", (feed_id, list(lines)))
        if lines:
            await _source_save(conn, feed_id, *lines.values())
    if until > (late := datetime.now(timezone.utc) + RENEW):
        # Kimlikler bir kez okunur: ic ice sorguda planlayici LIMIT'li aramayi satir satir yineleyip dakikalarca surebiliyordu
        async with owner_tx(owner) as conn:
            cur = await conn.execute("""SELECT id FROM core.nodes WHERE owner_id = %s AND kind = 'listing' AND source = 'supply' AND attributes #>> '{supply,feed}' = %s
                                           AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz < %s""", (owner, str(feed_id), late))
            old = [r["id"] for r in await cur.fetchall()]
        for i in range(0, len(old), STEP):  # parca parca: on binlerce ilan uzun sure kilitli kalmasin
            async with owner_tx(owner) as conn:
                await conn.execute("UPDATE core.nodes SET attributes = jsonb_set(attributes, '{expires_at}', to_jsonb(%s::text)) WHERE id = ANY(%s::uuid[]) AND status = 'active'",
                                   (until.isoformat(), old[i:i + STEP]))
    await _role(owner, feed_id, base)
    gate, done = asyncio.Semaphore(AT_ONCE), True
    # Resmi alinamayan urun sona kalir: buyuk katalogda her calisma ayni bozuk resimlerle vakit harcamasin
    bare = set(f["stats"].get("bare") or [])
    todo.sort(key=lambda x: x[0].sku in bare)

    async def one(it: Item, n: dict | None, line: dict, imgs: str, sig: str) -> str | None:
        # Ilanin yuzu (ad, resim, metin, tur) ilk tedarikcisinden kalir: satan degisince sayfa degismez
        face = (n["s"].get("face") or n["s"].get("feed")) if n and n["photos"] else str(feed_id)
        ours = face == str(feed_id)
        fresh = None if n and n["photos"] and (not ours or n["s"].get("imgs") == imgs) else await _photos(it.images, gate)
        if fresh == [] and not (n and n["photos"]):
            return "photo"
        async with owner_tx(owner) as conn:
            alive = await (await conn.execute("SELECT 1 FROM core.supply_feeds WHERE id = %s AND state = 'live' AND NOT coalesce(config -> 'off', '{}') ? %s FOR SHARE", (feed_id, it.sku))).fetchone()
            if not alive:                  # bu arada durduruldu, kapatildi ya da urun cekildi
                return None
            stock, old = line["stock"], {}
            if n:                          # bu arada odenen siparis stogu dusurmus olabilir: kayit kilitlenip yeniden sayilir
                old = (await (await conn.execute("SELECT attributes FROM core.nodes WHERE id = %s FOR UPDATE", (n["id"],))).fetchone())["attributes"]
                stock = max(0, min(stock, rule.stock_of(it, r0) - (await _taken(conn, owner, f["intent_id"], n["id"])).get(n["id"], 0)))
            elif line["gtin"]:             # ayni anda okunan iki katalog ayni barkodu iki kez acmasin
                await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 118))", (f"{owner}:{line['gtin']}",))
                if await (await conn.execute("SELECT 1 FROM core.supply_sources WHERE gtin = %s", (line["gtin"],))).fetchone():
                    return "again"
            ids = list((n or {}).get("photos") or [])
            if fresh:                      # hep ayni sirayla yazilir: ayni resimleri paylasan urunler birbirini kilitlemesin
                made = {b: str((await (await conn.execute("SELECT core.supply_photo_add(%s, %s) AS id", (feed_id, b))).fetchone())["id"])
                        for b in sorted(set(fresh), key=lambda b: hashlib.sha256(b).digest())}
                ids = [made[b] for b in fresh]
            title, attrs = attributes(it if ours else _faced(it, old), cfg, base, list(dict.fromkeys(ids)), stock, None if ours else old.get("type"), written.get(n["id"]) if n else None)
            attrs |= {"expires_at": until.isoformat(), **({"gtin": g} if (g := line["gtin"] or (old.get("gtin") if others is None else others.get(n and n["id"]))) else {}),
                      "supply": {"feed": str(feed_id), "job": str(f["intent_id"]), "sku": it.sku, "imgs": imgs if ours else n["s"].get("imgs"), "sig": sig, "face": face}}
            if n:
                await conn.execute("UPDATE core.nodes SET name = %s, status = 'active', attributes = %s WHERE id = %s AND owner_id = %s", (title, Jsonb(attrs), n["id"], owner))
                return None
            x = await (await conn.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, attributes)
                                             VALUES (%s, 'listing', %s, 'public', 'active', 'supply', %s, %s)
                                             ON CONFLICT (source, source_ref) WHERE source_ref IS NOT NULL
                                             DO UPDATE SET name = EXCLUDED.name, status = 'active', attributes = EXCLUDED.attributes RETURNING id""",
                                          (owner, title, _ref(feed_id, it.sku), Jsonb(attrs)))).fetchone()
            await _source_save(conn, feed_id, {**line, "id": x["id"]})
        return None

    async def safe(it: Item, *x) -> str | None:
        """Bir urunun hatasi oteki binlercesini durdurmaz: o urun beklemede kalir, sonraki okumada yeniden denenir."""
        nonlocal broken
        try:
            return await one(it, *x)
        except Exception:
            broken += 1
            if broken > BROKEN:            # tek urunun sorunu degil (veritabani, disk): is durur, nedeni kayda duser
                raise
            log.exception("katalog urunu islenemedi %s %s", feed_id, it.sku)
            return "failed"
    broken = 0

    for i in range(0, len(todo), 24):
        if time.monotonic() > deadline:
            done = False
            break
        for x, why in zip(todo[i:i + 24], await asyncio.gather(*(safe(*x) for x in todo[i:i + 24])), strict=True):
            (bare.add if why == "photo" else bare.discard)(x[0].sku)
            if why == "again":
                done = False
            elif why:
                held[why] += 1
    await _sweep(owner, feed_id)
    async with owner_tx(owner) as conn:
        chosen = set(cfg.get("categories") or {})
        fresh = [c for c in dict.fromkeys(i.cat for i in items) if c not in chosen and c not in set(cfg.get("seen_cats") or [])] if cfg.get("seen_cats") is not None else []
        extra = {} if cfg.get("seen_cats") is not None else {"seen_cats": list(dict.fromkeys(i.cat for i in items))[:supply.MAX_CATS]}
        await conn.execute("UPDATE core.supply_feeds SET stats = stats || %s::jsonb, config = (config - %s::text[]) || %s::jsonb WHERE id = %s",
                           (Jsonb({"held": dict(held), "jump": jump, "thin": supply.thin_rows(thin, cfg), "new_cats": fresh[:20], "twins": twins, "bare": sorted(bare)[:5000], "live": await state.on_sale(conn, owner, feed_id)}), ["agreed"] if done else [], Jsonb(extra), feed_id))
        if poke:
            await conn.execute("UPDATE core.supply_feeds SET due_at = now() WHERE id = ANY(%s) AND state = 'live'", (list(poke),))
        await conn.execute("UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, now() + make_interval(days => %s)) WHERE id = %s AND owner_id = %s",
                           (supply.TTL_DAYS, f["intent_id"], owner))
    return done, poke


async def _role(owner: UUID, feed_id: UUID, base: dict) -> None:
    """Is baska role tasindiysa (control.move) ilanlar da o rolun olur; parca parca, resim ve metne dokunmadan."""
    from app.agent.booking import role_ref
    from app.agent.roles import display

    now = {"role_ref": role_ref(base["role_edge_id"]), "role_label": display(base["role_name"] or "personal", base["role_label"])}
    async with owner_tx(owner) as conn:
        cur = await conn.execute("""SELECT id FROM core.nodes WHERE owner_id = %s AND kind = 'listing' AND source = 'supply' AND attributes #>> '{supply,feed}' = %s
                                       AND status = 'active' AND attributes ->> 'role_ref' IS DISTINCT FROM %s""", (owner, str(feed_id), now["role_ref"]))
        old = [r["id"] for r in await cur.fetchall()]
    for i in range(0, len(old), STEP):
        async with owner_tx(owner) as conn:
            await conn.execute("UPDATE core.nodes SET attributes = attributes || %s WHERE id = ANY(%s::uuid[]) AND owner_id = %s", (Jsonb(now), old[i:i + STEP], owner))


async def _sweep(owner: UUID, feed_id: UUID) -> None:
    """Hicbir urunde kalmayan resimleri siler. Uzarsa birakilir, katalogun geri kalanini durdurmaz: sonraki calisma yeniden dener."""
    try:
        async with owner_tx(owner) as conn:
            await conn.execute("SELECT set_config('statement_timeout', %s, true)", (SWEEP,))
            await conn.execute("SELECT core.supply_photos_sweep(%s)", (feed_id,))
    except errors.QueryCanceled:
        log.error("resim temizligi %s icinde bitmedi, birakildi: %s", SWEEP, feed_id)


def _faced(it: Item, old: dict) -> Item:
    """Baska tedarikcinin urunu, ilanda duran ad, metin ve markayla: fiyat, stok ve secenek bu tedarikcinindir."""
    mark = next((x["value"] for x in old.get("fields") or [] if x.get("label") == "Marka"), "")
    return replace(it, name=old.get("title") or it.name, text=old.get("text") or "", brand=mark)


async def _look(owner: UUID, f: dict, found: list[dict], ads: dict[UUID, dict]) -> tuple[list[dict], set[str]]:
    """Ayni urun onerilerinin resimleri karsilastirilir. Donus: saticiya sorulacaklar ve yalniz resmi tuttugu icin bekletilenler."""
    before = {x["sku"]: x for x in f["stats"].get("twins") or []}
    gate, found = asyncio.Semaphore(AT_ONCE), sorted(found, key=lambda x: -x["score"])[:same.MOST]

    async def one(x: dict) -> dict:
        old = before.get(x["sku"])
        if old and old["with"] == x["with"] and old.get("pic") is not None:
            return {**x, "pic": old["pic"]}
        pics, theirs = ads[UUID(x["with"])]["photos"], await _photos(x["img"], gate)
        if not pics or not theirs:
            return {**x, "pic": None}      # resim alinamadi: sonraki okumada yeniden bakilir
        async with owner_tx(owner) as conn:
            r = await (await conn.execute("SELECT body FROM core.page_images WHERE id = %s", (pics[0],))).fetchone()
        return {**x, "pic": bool(r) and await asyncio.to_thread(lambda: same.alike(same.mark(bytes(r["body"])), same.mark(theirs[0])))}
    out = [{k: v for k, v in x.items() if k != "img"} for x in await asyncio.gather(*(one(x) for x in found)) if x["score"] >= same.SURE or x["pic"]]
    return sorted(out, key=lambda x: (not x["pic"], -x["score"])), {x["sku"] for x in out if x["score"] < same.SURE}


def _live(n: dict | None) -> bool | None:
    return True if n and n["status"] == "active" else None


async def step(feed_id: UUID, owner: UUID, deadline: float) -> set[UUID]:
    """Alinmis (kilitli) bir katalogun sirasi: gerekiyorsa oku, yayindaysa uygula, kilidi birak. Donus: sirasi one alinan kataloglar."""
    err, due, had, poke = None, None, None, set()
    try:
        async with owner_tx(owner) as conn:
            f = await (await conn.execute(f"SELECT {supply.COLS} FROM core.supply_feeds WHERE id = %s", (feed_id,))).fetchone()
        now, ok, had = datetime.now(timezone.utc), True, f["due_at"]
        if f["read_at"] is None or f["state"] != "live" or now - f["read_at"] > EVERY - timedelta(minutes=5):
            ok = await _read(owner, f)
        if f["state"] == "live":
            due = datetime.now(timezone.utc) + EVERY
            if ok:
                done, poke = await _apply(owner, feed_id, deadline)
                due = due if done else datetime.now(timezone.utc)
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
    return poke


async def run(feed_id: UUID | None = None, seconds: float = SPENT) -> int:
    """Sirasi gelen kataloglar; feed_id verilirse yalniz o."""
    deadline, n = time.monotonic() + seconds, 0
    while time.monotonic() < deadline:
        async with anon_tx() as conn:
            c = await (await conn.execute("SELECT * FROM core.supply_claim(%s)", (feed_id,))).fetchone()
        if c is None:
            break
        try:      # suren sorgu da durur: kilidi dusen katalogu sonraki calisma alinca ayni is ust uste binmesin
            poke = await asyncio.wait_for(step(c["id"], c["owner_id"], deadline), HARD)
        except TimeoutError:
            log.error("katalog %d saniyede bitmedi, birakildi: %s", HARD, c["id"])
            break
        n += 1
        for x in poke if feed_id else ():       # butun siradakilere bakan calisma onlari zaten alir
            kick(x)
    return n


_running: set[asyncio.Task] = set()


def kick(feed_id: UUID) -> None:
    """Istek bitince hemen basla; surec kapanirsa zamanli gorev kaldigi yerden surdurur."""
    t = asyncio.create_task(run(feed_id))
    _running.add(t)
    t.add_done_callback(_running.discard)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    os.nice(10)                            # islemci sikisinca once site cevap verir
    try:
        async with anon_tx() as conn:
            if not await supply.installed(conn):
                return
            await catalog.refresh(conn)
            await actions.refresh(conn)
        # Metinler urunler yayina girdikce yazilir; birinin hatasi otekini yarida kesmez
        done, wrote, sent = await asyncio.gather(run(), texts.run(SPENT), send.run(SPENT), return_exceptions=True)
        for what, x in (("katalog", done), ("urun metni", wrote), ("siparis iletimi", sent)):
            if isinstance(x, BaseException):
                log.error("%s gorevi durdu", what, exc_info=x)
        log.info("katalog gorevi: %s, yazilan metin: %s, siparis iletimi: %s", done, wrote, sent)
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(main())
