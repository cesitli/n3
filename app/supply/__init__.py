"""Tedarikci katalogu (db/migrations/116_supply_catalog.sql).

Satici bayisi oldugu tedarikcinin urun baglantisini yapistirir; kategori, fiyat kurali ve teslimi secer, ornek fiyatlari
gorup bir kez onaylar. Katalog tek istir. Her urun sitedeki obur urun ilanlariyla ayni kayittir: ayni sayfa, ayni satin
alma karti (7.21), ayni siparis ve yazisma. Dosyayi okuyan ve urunleri yazan app/supply/worker.py'dir.

- Baglantida bayi anahtari vardir: sifreli durur, ekranda yalniz sitesinin adi gorunur, sohbete ve kayitlara yazilmaz.
- Alis fiyatini yalniz satici gorur; herkese acik kayda ve modele gitmez.
- Kodda tedarikci, sektor ya da tur adi yoktur.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import zlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import actions, catalog
from app.agent.flow import FlowError
from app.config import get_settings
from app.llm.redact import keyed
from app.places.tr import fold
from app.privacy import seal
from app.supply import feed, rule
from app.supply.feed import FeedError, Item
from app.supply.rule import PERCENT_MAX, Costs, Rule

SETUP, READY, LIVE = "setup", "supply_ready", "supply_live"      # isin asamalari: baglanti beklenir, urunler okundu, yayinda
TTL_DAYS = 90                             # her basarili okumada yenilenir
SAMPLES = 3
MAX_CATS = 3000
_LINK = re.compile(r"https?://\S+", re.I)
COLS = "id, owner_id, intent_id, host, config, stats, state, error, read_at, due_at, locked_at"


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LinksIn(_In):
    links: Annotated[str, Field(min_length=8, max_length=8000)]


class ShipIn(_In):
    kind: Annotated[str, Field(min_length=1, max_length=40)]
    fee_try: Annotated[int, Field(ge=0, le=100_000)] = 0


class SetupIn(_In):
    map: Annotated[dict[Literal[feed.CHOICES], Annotated[str, Field(max_length=120)]], Field(max_length=8)] | None = None
    categories: Annotated[dict[Annotated[str, Field(max_length=feed.CAT)], Annotated[str, Field(max_length=60)]], Field(max_length=MAX_CATS)] = {}
    rule: Rule = Rule()
    percents: Annotated[dict[Annotated[str, Field(max_length=feed.CAT)], Annotated[int, Field(ge=0, le=PERCENT_MAX)]], Field(max_length=MAX_CATS)] = {}   # kendi kar orani olan kategoriler
    delivery: Annotated[list[ShipIn], Field(max_length=6)] = []
    ship_days: Annotated[int, Field(ge=0, le=30)] = 3
    exempt: Annotated[str, Field(max_length=40)] | None = None
    costs: Costs | None = None       # None: yazilmis gider durur
    publish: bool = False
    consent: bool = False                # bayilik sozlesmesi bu sitede satisa ve gorsellere izin veriyor (13.19 a)


class SameIn(_In):
    """Oneriye cevap: yes ayni urun (tek ilan), no farkli urun (ayri ilan; birlesmisse ayrilir)."""
    yes: Annotated[list[Annotated[str, Field(min_length=1, max_length=80)]], Field(max_length=200)] = []
    no: Annotated[list[Annotated[str, Field(min_length=1, max_length=80)]], Field(max_length=200)] = []


# ---------------------------------------------------------------------------
# Sohbetten acilis
# ---------------------------------------------------------------------------
def asks(text: str) -> bool:
    """Cumle katalog baglama istegi mi. Sozcukler veridir (feed_fields.json `say`)."""
    ws = fold(_LINK.sub(" xml " if re.search(r"xml|feed|urun|product|export", text, re.I) else " ", text)).split()
    has = lambda k: any(k[1:] in w if k[0] == "*" else w.startswith(k) for w in ws)  # noqa: E731  "*bayi": sozcugun icinde
    return any(all(has(k) for k in group) for group in feed.words()["say"])


def takes(text: str) -> bool:
    """Bu mesaj sohbete gitmeden katalog isi olur mu: XML baglantisi (icinde anahtar olabilir) ya da acik istek."""
    links = _LINK.findall(text)
    if any(re.search(r"xml|feed", u, re.I) or keyed(u) and any(k in fold(u) for k in feed.words()["link"]) for u in links):
        return True
    return asks(text) and "?" not in _LINK.sub("", text)


async def has_one(conn: AsyncConnection, owner_id: UUID) -> bool:
    """Kisinin suren bir katalogu var mi: varsa baglantisiz soz ("XML'den kaç ürün geldi") o katalogla ilgilidir, ne istedigini model okur."""
    if not await installed(conn):
        return False
    cur = await conn.execute("""SELECT 1 FROM core.supply_feeds f JOIN core.intents i ON i.id = f.intent_id
                                 WHERE f.owner_id = %s AND f.state <> 'closed' AND i.ttl_expires_at > now() LIMIT 1""", (owner_id,))
    return await cur.fetchone() is not None


def linked(text: str) -> bool:
    return _LINK.search(text) is not None


def hidden(text: str) -> str:
    """Mesajin ekranda kalan hali: baglantinin icindeki anahtar gorunmez."""
    return _LINK.sub("(ürün bağlantısı)", text)


async def start(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, text: str, chosen: bool = False) -> UUID | None:
    """Katalog isini acar (chosen: rolu kisi secti); acik katalogu varsa ve yeni baglanti yazilmadiysa ona doner. Baglanti zaten bir katalogundaysa
    ikinci is acilmaz, o katalog doner; bos bekleyen katalog isi varsa baglanti ona yazilir. Kurulu degilse None."""
    kind = actions.catalog_kind()
    if kind is None or not await installed(conn):
        return None
    links = _LINK.findall(text)
    if not links:
        cur = await conn.execute("""SELECT f.intent_id FROM core.supply_feeds f JOIN core.intents i ON i.id = f.intent_id
                                     WHERE f.owner_id = %s AND f.state <> 'closed' AND i.ttl_expires_at > now()
                                     ORDER BY f.updated_at DESC LIMIT 1""", (owner_id,))
        if r := await cur.fetchone():
            return r["intent_id"]
    title = (actions.get(kind).label if not links else f"Tedarikçi ürünleri ({_host(links[0])})")[:120]
    if links:
        empty = await _empties(conn, owner_id)
        if there := await holds(conn, owner_id, links):
            for i in empty:
                await _drop(conn, owner_id, i)
            return there
        if empty:
            await conn.execute("""UPDATE core.intents SET goal_summary = %s, constraints = constraints || %s::jsonb,
                                      role_edge_id = CASE WHEN %s THEN %s::uuid ELSE role_edge_id END WHERE id = %s AND owner_id = %s""",
                               (title, Jsonb({"first_message": title}), chosen, role_edge_id, empty[0], owner_id))
            for i in empty[1:]:
                await _drop(conn, owner_id, i)
            await _first_links(conn, owner_id, empty[0], links)
            return empty[0]
    cur = await conn.execute(
        """INSERT INTO core.intents (owner_id, role_edge_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
           VALUES (%s, %s, %s, 'awaiting_user', %s, %s, %s, %s) RETURNING id""",
        (owner_id, role_edge_id, kind, SETUP, title, Jsonb({"route": kind, "first_message": title, "facts": {}, "answers": [], "round": 0}),
         datetime.now(timezone.utc) + timedelta(days=TTL_DAYS)))
    iid = (await cur.fetchone())["id"]
    await conn.execute("INSERT INTO core.supply_feeds (owner_id, intent_id) VALUES (%s, %s)", (owner_id, iid))
    await event(conn, owner_id, iid, "supply_started", {})
    if links:
        await _first_links(conn, owner_id, iid, links)
    return iid


async def _first_links(conn: AsyncConnection, owner_id: UUID, iid: UUID, links: list[str]) -> None:
    try:
        async with conn.transaction():
            await links_save(conn, owner_id, iid, " ".join(links))
    except FlowError as e:           # is acik kalir, nedeni ekranda yazar
        await conn.execute("UPDATE core.supply_feeds SET error = %s WHERE intent_id = %s", (str(e)[:300], iid))


async def _empties(conn: AsyncConnection, owner_id: UUID) -> list[UUID]:
    """Baglanti yapistirilmadan bekleyen katalog isleri, en yenisi basta."""
    cur = await conn.execute("""SELECT f.intent_id FROM core.supply_feeds f JOIN core.intents i ON i.id = f.intent_id
                                 WHERE f.owner_id = %s AND f.state = 'empty' AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled') ORDER BY f.created_at DESC""", (owner_id,))
    return [r["intent_id"] for r in await cur.fetchall()]


async def _drop(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Icine hicbir sey girilmemis katalog isini kapatir: listede bosuna beklemesin."""
    from app.agent.jobs import close_job

    await close_job(conn, owner_id, intent_id)


async def holds(conn: AsyncConnection, owner_id: UUID, urls: list[str]) -> UUID | None:
    """Bu baglantilarin hepsi kisinin acik bir katalogunda duruyorsa o is."""
    try:
        want = {feed.clean_url(u) for u in urls}
    except FeedError:
        return None
    cur = await conn.execute("SELECT id, intent_id FROM core.supply_feeds WHERE owner_id = %s AND host = ANY(%s) AND state NOT IN ('empty', 'closed') ORDER BY created_at",
                             (owner_id, list({_host(u) for u in want})))
    for r in await cur.fetchall():
        try:
            if want <= set(await links(conn, r["id"])):
                return r["intent_id"]
        except Exception:            # anahtar degismis: o katalogun baglantisi okunamiyor
            continue
    return None


async def installed(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT to_regclass('core.supply_feeds') IS NOT NULL AS ok")
    return (await cur.fetchone())["ok"]


async def event(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, kind: str, payload: dict) -> None:
    await conn.execute("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                          VALUES (%s, %s, 'user', 'app', 'inbound', %s, %s)""", (owner_id, intent_id, kind, Jsonb(payload)))


async def told(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> None:
    await conn.execute("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                          VALUES (%s, %s, 'agent', 'chat', 'outbound', 'chat_reply', %s)""", (owner_id, intent_id, Jsonb({"text": text})))


# ---------------------------------------------------------------------------
# Kayit
# ---------------------------------------------------------------------------
def _host(url: str) -> str:
    return (urlsplit(url).hostname or "tedarikçi").removeprefix("www.")[:200]


async def row(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    try:
        async with conn.transaction():
            cur = await conn.execute(f"SELECT {COLS} FROM core.supply_feeds WHERE intent_id = %s AND owner_id = %s", (intent_id, owner_id))
            r = await cur.fetchone()
    except errors.UndefinedTable as e:
        raise FlowError("Tedarikçi kataloğu henüz kurulmadı.", 503) from e
    if r is None or r["state"] == "closed":
        raise FlowError("iş bulunamadı", 404)
    return tidy(r)


def tidy(f: dict) -> dict:
    """Kaydedilmis kategori adlari dosyadaki bugunku bicime cevrilir (feed.path): eski secimler gecerli kalir."""
    cfg = f["config"]
    if cfg.get("categories"):
        cfg["categories"] = {feed.path(k): v for k, v in cfg["categories"].items()}
    if cfg.get("percents"):
        cfg["percents"] = {feed.path(k): v for k, v in cfg["percents"].items()}
    if cfg.get("seen_cats"):
        cfg["seen_cats"] = [feed.path(c) for c in cfg["seen_cats"]]
    return f


async def links_save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> UUID | None:
    """Baglantilar sifrelenip saklanir; dosya arka planda okunur. Donus: baglanti kisinin baska katalogundaysa o is (bu bos is kapanir)."""
    f = await row(conn, owner_id, intent_id)
    if not seal.ready():
        raise FlowError("Bağlantı şu an güvenle saklanamıyor. Biraz sonra yeniden dene.", 503)
    try:
        urls = list(dict.fromkeys(feed.clean_url(u) for u in re.split(r"\s+", text) if u.strip(" ,;")))
    except FeedError as e:
        raise FlowError(str(e), 422) from e
    if not 1 <= len(urls) <= feed.MAX_PARTS:
        raise FlowError(f"En çok {feed.MAX_PARTS} bağlantı yapıştırabilirsin.", 422)
    if f["state"] == "empty" and (there := await holds(conn, owner_id, urls)):
        await _drop(conn, owner_id, intent_id)
        return there
    if len({_host(u) for u in urls}) != 1:
        raise FlowError("Bütün bağlantılar aynı tedarikçinin olmalı. Öteki tedarikçi için ayrı katalog aç.", 422)
    if (new := _host(urls[0])) != f["host"] and f["state"] in ("live", "paused"):
        # Yayindaki urunler ve siparisler bu tedarikcinindir; stok kodlari baska tedarikcininkiyle karismasin
        raise FlowError(f"Bu katalog {f['host']} ürünlerinin. {new} için bağlantıyı sohbete yapıştır, ayrı bir katalog açayım.", 409)
    key = hmac.new(get_settings().hmac_key.encode(), ("supply:" + "\n".join(sorted(urls))).encode(), hashlib.sha256).digest()
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.supply_links_set(%s, %s, %s, %s)",
                               (f["id"], _host(urls[0]), seal.seal(json.dumps(urls), f"supply:{f['id']}"), key))
    except errors.UniqueViolation as e:
        mine = await holds(conn, owner_id, urls)
        raise FlowError("Bu bağlantı zaten başka bir kataloğunda. Orada saatte bir kendiliğinden okunuyor." if mine else
                        "Bu bağlantı başka bir hesapta kullanılıyor. Tedarikçinden kendi bayi bağlantını iste.", 409) from e
    return None


async def links(conn: AsyncConnection, feed_id: UUID) -> list[str]:
    cur = await conn.execute("SELECT core.supply_links(%s) AS s", (feed_id,))
    s = (await cur.fetchone())["s"]
    return json.loads(seal.unseal(s, f"supply:{feed_id}")) if s else []


def pack(items: list[Item]) -> bytes:
    return zlib.compress(json.dumps([i.row() for i in items], ensure_ascii=False, separators=(",", ":")).encode(), 6)


def unpack(b: bytes | None) -> list[Item]:
    xs = [Item(**r) for r in json.loads(zlib.decompress(bytes(b)))] if b else []
    names = {x.cat: feed.path(x.cat) for x in xs}
    for x in xs:
        x.cat = names[x.cat]
    return xs


async def items_of(conn: AsyncConnection, feed_id: UUID) -> list[Item]:
    cur = await conn.execute("SELECT snapshot FROM core.supply_feeds WHERE id = %s", (feed_id,))
    return await asyncio.to_thread(unpack, (await cur.fetchone())["snapshot"])


# ---------------------------------------------------------------------------
# Kategoriler ve urunun durumu
# ---------------------------------------------------------------------------
def product_types() -> list[catalog.Type]:
    """Urun ilani duzeni olan turler; ilki en genel olani (hepsinin ustu). Kendisi de altindaki bir tur de satis ilani
    almayan tur (meslek kolu: "Kasaplık") urunun turu degildir."""
    xs = [t for t in catalog.current().types.values() if catalog.listing_for(t.key).get("face") and "quote" not in catalog.closed_in(t.key)]
    kind = listing_kind()
    under = Counter(k for t in xs if kind in t.routes for k in catalog.path(t.key))
    return sorted((t for t in xs if under[t.key]), key=lambda t: (-under[t.key], t.label))


def listing_kind() -> str:
    """Urunun ilan islemi: sozlukteki ilk, tutar soran satis ilani. Anahtari kodda yazmaz."""
    return next(x.key for x in actions.current().ordered() if x.flow == "listing" and x.side == "supply" and actions.money_question(x.key))


def type_for(cat: str, types: list[catalog.Type]) -> str | None:
    """Tedarikcinin kategori adina uyan tur: en alt duzeyden baslanir. Ad turle bitmeli: "Cep Telefonu Aksesuarları"
    telefon degildir. Ust duzeyden yalniz altinda baska tur olan genis tur alinir (Elektronik > Kılıf elektroniktir,
    Cep Telefonu > Kılıf telefon degildir). Uyan yoksa en genel urun turu."""
    wide = {k for t in types for k in catalog.path(t.key)[1:]}
    for i, part in enumerate(reversed(re.split(r"\s*(?:>|/|\||»|,)\s*", cat))):
        hit = [t for t in types if (i == 0 or t.key in wide) and _ends(fold(part), fold(t.label))]
        if hit:
            return max(hit, key=lambda t: len(t.label)).key
    return types[0].key if types else None


def _ends(text: str, label: str) -> bool:
    """Metin bu adla mi bitiyor; cogul eki sayilmaz: "Erkek Gömlekleri" -> gömlek, "Kol Saatleri" -> kol saati."""
    a, b = text.split(), label.split()
    if not b or len(a) < len(b) or a[-len(b):-1] != b[:-1]:
        return False
    root = b[-1][:-1] if len(b) > 1 and b[-1][-1] in "iu" else b[-1]
    return re.fullmatch(rf"{re.escape(root)}(?:l[ae]r)?i?u?", a[-1]) is not None


@lru_cache(maxsize=1)
def _bans() -> tuple[re.Pattern, dict[str, re.Pattern | None]]:
    w = feed.words()["banned"]
    one = lambda xs: re.compile(r"\b(" + "|".join(re.escape(x) for x in sorted(xs, key=len, reverse=True)) + ")")  # noqa: E731
    return re.compile(one(w).pattern + r"(?=\b|s[iu]\b)"), {k: one(ok) if ok else None for k, ok in w.items()}


def banned(name: str) -> bool:
    """Internetten satisi yasak ya da izne bagli mal (13.19 e). Liste veridir; her sozcugun kendi istisnasi vardir."""
    n, (rx, ok) = fold(name), _bans()
    return any(ok[m.group(1)] is None or not ok[m.group(1)].search(n) for m in rx.finditer(n))


_PHONE = re.compile(r"(?<![\d-])(?:\+?90[\s-]?)?\(?0?5\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?![\d-])")
_MAIL = re.compile(r"[\w.+-]+@[\w-]+\.[a-z]", re.I)


def bad_name(name: str) -> bool:
    """Tedarikcinin urun adi ilana yazilabilir mi. Kisinin yazdigi addan farki: olcu ve kod dizileri telefon sayilmaz,
    "sağlık takipli saat" bir kisinin saglik bilgisi degildir."""
    from app.agent.listing_face import NAME_MAX, NAME_MIN
    from app.cards.schema import _check_text
    from app.seo import LINKISH

    if not NAME_MIN <= len(name) <= NAME_MAX or _MAIL.search(name) or _PHONE.search(name) or LINKISH.search(name.replace("@", " ")):
        return True
    try:
        _check_text(name)
    except ValueError:
        return True
    return False


def rule_of(config: dict) -> rule.Rule:
    return rule.Rule.model_validate(config.get("rule") or {})


def rule_for(config: dict, cat: str) -> rule.Rule:
    """Kategorinin kurali: kendi kar orani varsa o, yoksa genel oran; gerisi ortaktir."""
    r, own = rule_of(config), (config.get("percents") or {}).get(cat)
    return r if own is None else r.model_copy(update={"percent": own})


def why_not(it: Item, config: dict, was: int | None = None) -> str | None:
    """Urun neden yayinda degil; None: yayinlanabilir (resmi ayrica denetlenir)."""
    if not (config.get("categories") or {}).get(it.cat):
        return "category"
    if it.sku in (config.get("off") or {}):       # satici bu urunu cekti (supply/goods.py)
        return "off"
    if banned(it.name):
        return "banned"
    if bad_name(short_name(it.name)):
        return "name"
    r = rule_for(config, it.cat)
    why = rule.state(it, r, was, agreed=bool(config.get("agreed")))
    return "thin" if why is None and not config.get("loss_ok") and (n := left_of(it, config, r)) is not None and n < 0 else why


def left_of(it: Item, config: dict, r: rule.Rule) -> float | None:
    """Giderler dusunce bir adetten kalan; satici gider yazmadiysa None."""
    c = config.get("costs") or {}
    return round(float(rule.left(rule.price(it.buy, r), rule.cost(it.buy, r), c)), 2) if c.get("ship") or c.get("fee") else None


def short_name(name: str) -> str:
    """Ilandaki ad; tedarikcinin sona ekledigi ic kod yazilmaz: "Bardak-(5775)" -> "Bardak"."""
    return feed.plain(re.sub(r"\s*-\s*\(\d{3,}\)\s*$", "", name), 80)


# ---------------------------------------------------------------------------
# Ekran
# ---------------------------------------------------------------------------
def _sample(it: Item, r: rule.Rule) -> dict:
    p, c = rule.price(it.buy, r), rule.cost(it.buy, r)
    return {"name": short_name(it.name), "category": it.cat, "sku": it.sku, "buy": it.buy, "stock": it.stock, "price": p, "left": round(p - float(c), 2),
            "options": [o[0] for o in it.options][:12]}


_known: dict[UUID, tuple[tuple, tuple]] = {}      # katalog -> (hangi okuma ve secim, sonucu); ekran sik yenilenir
_one = asyncio.Lock()


async def _facts(conn: AsyncConnection, f: dict) -> tuple[int, Counter, int, Counter, list[Item]]:
    """Ekrandaki sayilar: urun, kategori basina urun, secilen urun, bekleyenler ve ornekler. On binlerce urunde agirdir:
    dosya ya da secim degismedikce yeniden hesaplanmaz, ayni anda tek katalog acilir."""
    cfg = {**f["config"], "agreed": True}
    key = (f["read_at"], json.dumps([cfg.get(k) for k in ("categories", "rule", "percents", "costs", "loss_ok", "off")], sort_keys=True))
    if (hit := _known.get(f["id"])) and hit[0] == key:
        return hit[1]

    def work(blob: bytes) -> tuple:
        items, known = unpack(blob), cfg.get("categories") or {}
        on = [i for i in items if known.get(i.cat)]
        return (len(items), Counter(i.cat for i in items), len(on), Counter(filter(None, (why_not(i, cfg) for i in on))),
                sorted(on or items, key=lambda i: not i.images)[:SAMPLES])
    async with _one:
        cur = await conn.execute("SELECT snapshot FROM core.supply_feeds WHERE id = %s", (f["id"],))
        out = await asyncio.to_thread(work, (await cur.fetchone())["snapshot"])
    if len(_known) >= 200:
        _known.pop(next(iter(_known)))
    _known[f["id"]] = (key, out)
    return out


async def wake(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> UUID | None:
    """Kategorileri henuz turlere eslenmemis kurulum (117 oncesi) ekran acilinca bir kez yeniden okunur."""
    cur = await conn.execute("""UPDATE core.supply_feeds SET due_at = now() WHERE intent_id = %s AND owner_id = %s AND state = 'setup'
                                   AND due_at IS NULL AND locked_at IS NULL AND NOT stats ? 'types' RETURNING id""", (intent_id, owner_id))
    r = await cur.fetchone()
    return r and r["id"]


async def view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    from app.agent import match, orders, sellers
    from app.supply import send, state, texts

    f = await row(conn, owner_id, intent_id)
    cfg, st = f["config"], f["stats"]
    out = {"state": f["state"], "host": f["host"], "error": f["error"], "read_at": f["read_at"], "busy": f["locked_at"] is not None or (f["due_at"] is not None and f["due_at"] <= datetime.now(timezone.utc)),
           "max": get_settings().supply_max_items}
    if f["state"] in ("empty", "reading"):
        return out
    total, count, on, why, pick = await _facts(conn, f)
    types = product_types()
    r = rule_of(cfg)
    known, keys = cfg.get("categories") or {}, {t.key for t in types}
    found = {c: k for c, k in (st.get("types") or {}).items() if k in keys}      # okurken eslenenler (app/supply/types.py)
    # Yayina girmemis taslakta genel turde kalmis kategori de eslenen turu alir
    old = lambda c: None if f["state"] == "setup" and c in found and known.get(c) == types[0].key else known.get(c)  # noqa: E731
    cats = [{"name": c, "count": n, "type": old(c) or found.get(c) or type_for(c, types), "on": bool(known.get(c)),
             "percent": (cfg.get("percents") or {}).get(c)} for c, n in count.most_common(MAX_CATS)]
    used = Counter(c["type"] for c in cats)            # listede once bu dosyada gecen turler
    near = types[:1] + sorted(types[1:], key=lambda t: not used[t.key])
    seller = await sellers.view(conn, owner_id)
    cur = await conn.execute("SELECT live FROM core.sellers WHERE owner_id = %s", (owner_id,))
    closed = await sellers.closed(conn, ((await cur.fetchone()) or {}).get("live"))
    kinds = await orders.delivery_kinds(conn)
    live = None
    if f["state"] in ("live", "paused"):
        cur = await conn.execute("""SELECT count(*) AS n FROM core.nodes WHERE kind = 'listing' AND source = 'supply' AND attributes #>> '{supply,feed}' = %s
                                     AND owner_id = %s AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz > now()""", (str(f["id"]), owner_id))
        live = (await cur.fetchone())["n"]
    return {**out, "count": total, "unread": st.get("bad", 0), "map": {k: v for k, v in (cfg.get("map") or {}).items() if k in feed.CHOICES},
            "fields": st.get("fields") or [], "categories": cats, "types": [{"id": t.key, "label": t.label} for t in near],
            "rule": r.model_dump(), "ready": on - sum(why.values()),
            "waiting": [{"why": rule.WAIT[k], "count": n} for k, n in why.most_common()],
            "samples": [_sample(i, rule_for(cfg, i.cat)) for i in pick], "delivery_kinds": [{"id": k, "label": v["label"], "address": bool(v.get("address"))} for k, v in kinds.items()],
            "exempts": await sellers.exempts(conn), "delivery": cfg.get("delivery") or [], "ship_days": cfg.get("ship_days", 3), "exempt": cfg.get("exempt"),
            "costs": {k: (cfg.get("costs") or {}).get(k) or 0 for k in ("ship", "fee")}, "thin": st.get("thin") or [],
            "seller": {k: v for k, v in seller.items() if k != "values"}, "closed": closed, "approved": bool(cfg.get("approved_at")),
            "texts": await texts.summary(conn, owner_id, f) if f["state"] == "live" else None,
            "send": await send.view(conn, owner_id, f) if live is not None else None,
            "status": state.say({**f, "stats": {**st, "texts": f["state"] == "live" and bool(await texts.waiting(conn, [f["id"]]))}}, live),      # sag bolumdeki cumle kartla birlikte yenilenir
            "live": live, "held": [{"id": k, "why": rule.WAIT.get(k, k), "count": n} for k, n in (st["held"] if "held" in st else why).items()] if live is not None else [],      # ilk yayin surerken de nedeni yazar
            "jump": st.get("jump") or [], "drop": st.get("drop"), "new_categories": st.get("new_cats") or [],
            "twins": st.get("twins") or [], "joined": await _joined(conn, f["id"]) if live is not None else [],
            "orders": await orders.job_orders(conn, owner_id, intent_id), "interests": await match.received(conn, owner_id, intent_id)}


async def _joined(conn: AsyncConnection, feed_id: UUID) -> list[dict]:
    """Bu katalogun baska tedarikcisi de olan urunleri: hangi tedarikciler, hangisi satiyor."""
    cur = await conn.execute("""SELECT s.sku, n.id, n.name, n.attributes #>> '{supply,feed}' = s.feed_id::text AS sells, array_agg(f.host ORDER BY f.host) AS others
                                  FROM core.supply_sources s JOIN core.nodes n ON n.id = s.listing_id JOIN core.supply_sources o ON o.listing_id = s.listing_id AND o.feed_id <> s.feed_id
                                  JOIN core.supply_feeds f ON f.id = o.feed_id WHERE s.feed_id = %s GROUP BY 1, 2, 3, 4 ORDER BY n.name LIMIT 100""", (feed_id,))
    return [{**r, "id": str(r["id"])} for r in await cur.fetchall()]


async def suppliers(conn: AsyncConnection, listing_id: UUID) -> list[dict]:
    """Urunun tedarikcileri: stok, alis, okunma saati; su an satan basta. Yalniz sahibi okuyabilir (RLS)."""
    cur = await conn.execute("""SELECT f.host, s.sku, s.buy::float AS buy, s.stock, s.read_at, n.attributes #>> '{supply,feed}' = f.id::text AS sells
                                  FROM core.supply_sources s JOIN core.supply_feeds f ON f.id = s.feed_id JOIN core.nodes n ON n.id = s.listing_id
                                 WHERE s.listing_id = %s AND f.state <> 'closed' ORDER BY 6 DESC, s.stock = 0, s.cost NULLS LAST""", (listing_id,))
    return await cur.fetchall()


async def answer(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: SameIn) -> dict:
    """Satici "ayni urun mu" onerisini cevapladi; katalog hemen yeniden uygulanir."""
    f = await row(conn, owner_id, intent_id)
    if f["state"] != "live":
        raise FlowError("Katalog yayında değil.", 409)
    asked = {x["sku"]: x for x in f["stats"].get("twins") or []}
    cfg = dict(f["config"])
    if any(s not in asked for s in body.yes):
        raise FlowError("Bu öneri artık yok. Sayfayı yenile.", 409)
    no = set(body.no)
    cfg["same"] = {**{k: v for k, v in (cfg.get("same") or {}).items() if k not in no}, **{s: asked[s]["with"] for s in body.yes if s not in no}}
    cfg["not_same"] = list(dict.fromkeys([*(x for x in cfg.get("not_same") or [] if x not in cfg["same"]), *body.no]))[-3000:]
    # Birlesmisi ayirmak: bu tedarikcinin satiri kalkar, urun ayri ilan olur; ortak ilan oteki tedarikciyle surer
    cur = await conn.execute("""DELETE FROM core.supply_sources s WHERE s.feed_id = %s AND s.sku = ANY(%s)
                                   AND EXISTS (SELECT 1 FROM core.supply_sources o WHERE o.listing_id = s.listing_id AND o.feed_id <> s.feed_id) RETURNING s.listing_id""", (f["id"], body.no))
    if ids := [r["listing_id"] for r in await cur.fetchall()]:
        await conn.execute("""UPDATE core.nodes SET status = 'archived' WHERE id = ANY(%s) AND owner_id = %s AND attributes #>> '{supply,feed}' = %s""", (ids, owner_id, str(f["id"])))
        await _wake_others(conn, f["id"], ids)
    left = [x for x in asked.values() if x["sku"] not in no and x["sku"] not in body.yes]
    await conn.execute("UPDATE core.supply_feeds SET config = %s, stats = stats || %s::jsonb, due_at = now() WHERE id = %s", (Jsonb(cfg), Jsonb({"twins": left}), f["id"]))
    await event(conn, owner_id, intent_id, "supply_same", {"yes": len(body.yes), "no": len(body.no)})
    return await view(conn, owner_id, intent_id)


async def _wake_others(conn: AsyncConnection, feed_id: UUID, listings: list[UUID]) -> None:
    """Bu urunleri veren oteki kataloglarin sirasi one alinir: satis onlardan surer."""
    await conn.execute("""UPDATE core.supply_feeds SET due_at = now() WHERE state = 'live' AND id <> %s
                             AND id IN (SELECT feed_id FROM core.supply_sources WHERE listing_id = ANY(%s))""", (feed_id, listings))


async def due(conn: AsyncConnection, owner_id: UUID) -> list[UUID]:
    cur = await conn.execute("SELECT id FROM core.supply_feeds WHERE owner_id = %s AND due_at <= clock_timestamp() AND locked_at IS NULL AND state IN ('reading', 'setup', 'live')", (owner_id,))
    return [r["id"] for r in await cur.fetchall()]


async def save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: SetupIn) -> dict:
    """Kural kaydedilir (ornek fiyatlar yenilenir); publish: satici gordugunu onayladi, katalog yayina girer."""
    from app.agent import match, orders, sellers

    f = await row(conn, owner_id, intent_id)
    if f["state"] in ("empty", "reading"):
        raise FlowError("Ürünler henüz okunmadı.", 409)
    cfg = dict(f["config"])
    keys = {t.key for t in product_types()}
    if any(v not in keys for v in body.categories.values()):
        raise FlowError("Bu seçenek artık yok. Sayfayı yenile.", 409)
    remap = body.map is not None and any((cfg.get("map") or {}).get(k) != v for k, v in body.map.items())
    if remap:
        have = {x["key"] for x in f["stats"].get("fields") or []}
        if any(v and v not in have for v in body.map.values()):
            raise FlowError("Bu alan dosyada yok. Sayfayı yenile.", 409)
        cfg["map"] = {**(cfg.get("map") or {}), **body.map}
    kinds, ex = await orders.delivery_kinds(conn), {e["id"] for e in await sellers.exempts(conn)}
    if any(d.kind not in kinds for d in body.delivery) or len({d.kind for d in body.delivery}) != len(body.delivery) or (body.exempt and body.exempt not in ex):
        raise FlowError("Bu seçenek artık yok. Sayfayı yenile.", 409)
    old = cfg
    cfg = _drafted(cfg, body, kinds)
    if any(old.get(k) != cfg.get(k) for k in ("rule", "percents", "costs")):
        cfg.pop("loss_ok", None)             # zararina satis onayi o gunku fiyat ve gider icindi
    state, due = f["state"], f["due_at"]
    if body.publish:
        if remap:
            raise FlowError("Alanları değiştirdin. Önce örnek ürünlere yeniden bak.", 409)
        if not body.categories:
            raise FlowError("En az bir kategori seç.", 422)
        if not body.delivery:
            raise FlowError("En az bir teslim şekli seç.", 422)
        if not body.consent:
            raise FlowError("Satış ve görsel iznini onaylaman gerekiyor.", 422)
        cur = await conn.execute("SELECT live FROM core.sellers WHERE owner_id = %s", (owner_id,))
        if why := await sellers.closed(conn, ((await cur.fetchone()) or {}).get("live")):
            raise FlowError(why, 409)
        await match._accept_terms(conn, owner_id, await match._intent(conn, owner_id, intent_id), True)
        cfg |= {"approved_at": datetime.now(timezone.utc).isoformat(), "agreed": True}
        state, due = "live", datetime.now(timezone.utc)
        await conn.execute("UPDATE core.intents SET phase = %s WHERE id = %s AND owner_id = %s", (LIVE, intent_id, owner_id))
        await event(conn, owner_id, intent_id, "supply_approved", {"categories": len(body.categories), "rule": cfg["rule"], "own": len(cfg["percents"])})
    elif f["state"] in ("live", "paused"):
        raise FlowError("Değişikliği yayınlamak için onayla.", 409)
    elif remap:
        due = datetime.now(timezone.utc)
    await conn.execute("UPDATE core.supply_feeds SET config = %s, state = %s, due_at = %s WHERE id = %s", (Jsonb(cfg), state, due, f["id"]))
    return await view(conn, owner_id, intent_id)


def _drafted(cfg: dict, body: SetupIn, kinds: dict[str, dict]) -> dict:
    """Karttaki secimlerle ayar."""
    paid = [d.fee_try for d in body.delivery if (kinds.get(d.kind) or {}).get("address")]
    costs = body.costs.model_dump() if body.costs else {k: v for k, v in (cfg.get("costs") or {}).items() if k != "paid"}
    return {**cfg, "categories": body.categories, "rule": body.rule.model_dump(), "percents": {c: n for c, n in body.percents.items() if c in body.categories},
            "delivery": [d.model_dump() for d in body.delivery], "ship_days": body.ship_days, "exempt": body.exempt,
            **({"costs": {**costs, "paid": min(paid) if paid else None}} if costs else {})}


async def check(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: SetupIn) -> dict:
    """Karttaki, henuz kaydedilmemis fiyat ve giderlerle kac urun zarar eder. Hicbir sey yazmaz."""
    from app.agent import orders

    f = await row(conn, owner_id, intent_id)
    if f["state"] in ("empty", "reading"):
        raise FlowError("Ürünler henüz okunmadı.", 409)
    cfg = {**_drafted(f["config"], body, await orders.delivery_kinds(conn)), "agreed": True, "loss_ok": None}
    cur = await conn.execute("SELECT snapshot FROM core.supply_feeds WHERE id = %s", (f["id"],))
    blob = (await cur.fetchone())["snapshot"]

    def work() -> dict:
        bad = [i for i in unpack(blob) if cfg["categories"].get(i.cat) and why_not(i, cfg) == "thin"]
        return {"thin": len(bad), "worst": thin_rows(bad, cfg)[:3]}
    async with _one:
        return await asyncio.to_thread(work)


def thin_rows(items: list[Item], cfg: dict) -> list[dict]:
    """Zarar eden urunler, en cok zarar eden basta."""
    out = [{"name": short_name(i.name), "price": rule.price(i.buy, r), "left": left_of(i, cfg, r)} for i in items for r in [rule_for(cfg, i.cat)]]
    return sorted(out, key=lambda x: x["left"])[:20]


async def act(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, action: str) -> dict:
    """prices: cok degisen fiyatlar yayinlansin · drop: azalan dosya gecerli · loss: zarar edenler de satilsin · pause / resume · read: simdi oku."""
    f = await row(conn, owner_id, intent_id)
    now = datetime.now(timezone.utc)
    if f["state"] not in ("live", "paused"):
        raise FlowError("Katalog yayında değil.", 409)
    cfg = dict(f["config"])
    if action == "prices":
        cfg["agreed"] = True
    elif action == "drop":
        cfg["drop_ok"] = True
    elif action == "loss":
        cfg["loss_ok"] = True
    state = {"pause": "paused", "resume": "live"}.get(action, f["state"])
    await conn.execute("UPDATE core.supply_feeds SET config = %s, state = %s, due_at = %s, read_at = CASE WHEN %s THEN NULL ELSE read_at END WHERE id = %s",
                       (Jsonb(cfg), state, None if state == "paused" else now, action in ("drop", "resume", "read"), f["id"]))
    if action == "pause":
        cur = await conn.execute("""UPDATE core.nodes SET status = 'archived' WHERE kind = 'listing' AND source = 'supply' AND status = 'active'
                                       AND attributes #>> '{supply,feed}' = %s AND owner_id = %s RETURNING id""", (str(f["id"]), owner_id))
        await _wake_others(conn, f["id"], [r["id"] for r in await cur.fetchall()])
    await event(conn, owner_id, intent_id, "supply_" + action, {})
    return await view(conn, owner_id, intent_id)


# ---------------------------------------------------------------------------
# Siparisi tedarikciye iletme: ilk adim elle (Bolum 3)
# ---------------------------------------------------------------------------
async def _sold(conn: AsyncConnection, owner_id: UUID, o: dict) -> tuple[dict | None, Item | None, str, str]:
    """Siparisin katalogu, dosyadaki urunu, secenegi ve tedarikcideki stok kodu."""
    cur = await conn.execute("SELECT id, host, state FROM core.supply_feeds WHERE id = %s AND owner_id = %s", (o["feed"], owner_id))
    f = await cur.fetchone()
    it = next((x for x in await items_of(conn, f["id"]) if x.sku == o["supply"]["sku"]), None) if f and f["state"] != "closed" else None
    choice = ", ".join(c["value"] for c in (o["terms"] or {}).get("choice") or [])
    return f, it, choice, next((x[3] for x in (it.options if it else []) if x[0] == choice and x[3]), None) or o["supply"]["sku"]


async def sku_of(conn: AsyncConnection, owner_id: UUID, o: dict) -> str:
    return (await _sold(conn, owner_id, {**o, "feed": o["supply"].get("feed")}))[3]


async def forward(conn: AsyncConnection, owner_id: UUID, order_id: UUID) -> dict:
    """Tedarikcinin paneline yapistirilacak bilgi. Adres acildigi icin gorulme kayda gecer (8.7 d)."""
    from app.agent import orders

    cur = await conn.execute("""SELECT o.items, o.terms, o.supply, o.contact, o.status, coalesce(o.supply ->> 'feed', n.attributes #>> '{supply,feed}') AS feed FROM core.shop_orders o
                                  LEFT JOIN core.nodes n ON n.id = o.listing_id WHERE o.id = %s AND o.owner_id = %s AND o.supply ? 'sku'""", (order_id, owner_id))
    o = await cur.fetchone()
    if o is None or o["status"] != "accepted":
        raise FlowError("Sipariş bulunamadı ya da artık iletilemez.", 404)
    f, it, choice, sku = await _sold(conn, owner_id, o)
    qty = o["items"][0]["qty"]
    try:
        a = (await orders.open_address(conn, order_id))["address"]
    except FlowError as e:                # elden teslimde adres yoktur
        if e.status not in (404, 410):
            raise
        a = {}
    rows = [("Ürün", o["items"][0]["name"]), ("Stok kodu", sku), ("Seçenek", choice), ("Adet", str(qty)), ("Alıcı", o["contact"].get("name")),
            ("Telefon", "0" + str(o["contact"].get("phone") or "")[3:]), ("Adres", a.get("line")), ("İlçe / il", " / ".join(filter(None, (a.get("district"), a.get("city"))))),
            ("Not", o["contact"].get("note"))]
    stock = next((x[1] for x in it.options if x[0] == choice), it.stock) if it else None
    return {"host": f and f["host"], "rows": [{"k": k, "v": v} for k, v in rows if v], "buy": round(it.buy * qty, 2) if it else None,
            "enough": None if stock is None else stock >= qty, "sent_at": o["supply"].get("sent_at")}


async def sent(conn: AsyncConnection, order_id: UUID) -> None:
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.supply_sent(%s)", (order_id,))
    except errors.NoDataFound as e:
        raise FlowError("Sipariş bulunamadı ya da artık iletilemez.", 404) from e
