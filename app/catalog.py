"""Platform katalogu: is turleri, isletme turleri (hazir hizmet listeleri), yol metinleri, kategori adlari.

Bu listeler kodda degil veritabanindadir: `core.nodes` icinde sahipsiz (owner_id NULL) platform
dugumleri (006_catalog.sql). Kod yalniz akislari (teklif, randevu, ilan) bilir; hangi is turu var,
hangi isletmenin hazir hizmetleri ne, hangi kategoriye bakilir gibi bilgiler buradan okunur.

  kind='trade'          is turu <-> Overture kategorileri, talep metninde aranan kokler
  kind='service_type'   randevu sayfasi isletme turu + hazir hizmet listesi (ad, sure)
  kind='journey'        yol (get_service, booking, ...) metinleri: onay sorusu, esnafa giden mesaj
  kind='place_category' Overture kategorisinin Turkce adi

Yeni tur eklemek kod degisikligi istemez: veritabanina eklenir (ya da onerilen tur onaylanir).
Modelin/kullanicinin onerdigi yeni turler 'proposed' durumunda ve gizli kaydedilir (`propose`);
yonetici onaylayana kadar hicbir akista kullanilmaz (Anayasa 1.1: model onerir, cekirdek karar verir).

Okuma: uygulama acilisinda ve sonra her REFRESH_SECONDS saniyede bir veritabanindan yuklenir. Senkron
kod (`trade_for`, `guess_type`) bellekteki son kopyayi kullanir. Veritabaninda katalog yoksa (006
yuklenmemisse) `db/seed/catalog.json` tohum dosyasi kullanilir; birim testleri de onu kullanir.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app.places.tr import fold

log = logging.getLogger("n3.catalog")

SEED_PATH = Path(__file__).resolve().parent.parent / "db" / "seed" / "catalog.json"
KINDS = ("trade", "service_type", "journey", "place_category")
REFRESH_SECONDS = 300
SERVICE_ROUTES = frozenset({"get_service", "booking"})
OTHER_TYPE = "diger"   # randevu sayfasi: listede olmayan isletme turu (her zaman vardir)


@dataclass(frozen=True)
class Trade:
    key: str
    label: str                    # tekil: "boyacı"
    words: tuple[str, ...]        # talep metninde aranan kokler (katlanmis)
    cats: tuple[str, ...]         # dogrudan o isi yapan Overture kategorileri
    near: tuple[str, ...] = ()    # genis kategoriler: yalniz adda `name_words` gecerse
    name_words: tuple[str, ...] = ()
    avoid: tuple[str, ...] = ()   # adda geciyorsa elenir
    routes: frozenset[str] = SERVICE_ROUTES


@dataclass(frozen=True)
class ServiceType:
    key: str
    label: str
    trade: str | None
    services: tuple[tuple[str, int], ...]   # (ad, varsayilan sure dk)
    words: tuple[str, ...] = ()             # cumleden tahmin icin katlanmis kokler
    guess_rank: int = 1000                  # esit eslesmede kucuk olan kazanir ("berber" > "salon")


@dataclass(frozen=True)
class Journey:
    key: str
    label: str               # kullaniciya gorunen is turu adi ("Hizmet talebi")
    confirm_label: str       # onay sorusu
    consequence: str         # onaylarsa ne olur
    pick_title: str          # kisi secimi karti basligi
    pick_purpose: str        # contact_pick amaci (kayit)
    wa_text: str             # wa.me mesajinin "...istiyorum" kismi
    provider_subtitle: str   # magic link kartinin alt basligi
    price_label: str
    when_label: str
    note: str | None = None  # onay kartinda ek bilgi


_JOURNEY_FIELDS = ("label", "confirm_label", "consequence", "pick_title", "pick_purpose", "wa_text",
                   "provider_subtitle", "price_label", "when_label")


@dataclass(frozen=True)
class Catalog:
    trades: tuple[Trade, ...]
    types: dict[str, ServiceType]
    journeys: dict[str, Journey]
    cat_labels: dict[str, str]
    source: str = "seed"
    by_key: dict[str, Trade] = field(init=False)
    all_categories: frozenset[str] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_key", {t.key: t for t in self.trades})
        object.__setattr__(self, "all_categories", frozenset(c for t in self.trades for c in t.cats + t.near))


# ---------------------------------------------------------------------------
# Satirlardan katalog kurma (tohum dosyasi ve veritabani ayni bicimi kullanir)
# ---------------------------------------------------------------------------
def _strs(v) -> tuple[str, ...]:
    return tuple(str(x) for x in v) if isinstance(v, list) else ()


def _trade(key: str, a: dict) -> Trade:
    words = tuple(fold(w) for w in _strs(a.get("words")))
    if not a.get("label") or not words or not _strs(a.get("cats")):
        raise ValueError("label, words ve cats zorunlu")
    return Trade(key, str(a["label"]), words, _strs(a.get("cats")), _strs(a.get("near")),
                 tuple(fold(w) for w in _strs(a.get("name_words"))), tuple(fold(w) for w in _strs(a.get("avoid"))),
                 frozenset(_strs(a.get("routes"))) or SERVICE_ROUTES)


def _type(key: str, a: dict) -> ServiceType:
    svcs = []
    for s in a.get("services") or []:
        name, mins = str(s["name"]).strip(), int(s["minutes"])
        if not 2 <= len(name) <= 40 or not 5 <= mins <= 480:
            raise ValueError(f"gecersiz hizmet: {s}")
        svcs.append((name, mins))
    if not a.get("label"):
        raise ValueError("label zorunlu")
    return ServiceType(key, str(a["label"]), a.get("trade") or None, tuple(svcs),
                       tuple(fold(w) for w in _strs(a.get("words"))), int(a.get("guess_rank", 1000)))


def _journey(key: str, a: dict) -> Journey:
    missing = [f for f in _JOURNEY_FIELDS if not a.get(f)]
    if missing:
        raise ValueError(f"eksik alan: {missing}")
    return Journey(key, *(str(a[f]) for f in _JOURNEY_FIELDS), note=a.get("note") or None)


def build(rows: dict[str, list[tuple[str, dict]]], source: str, fallback: Catalog | None = None) -> Catalog:
    """rows: tur -> [(anahtar, nitelikler)] (siraya gore). Bozuk satir atlanir ve gunluge yazilir;
    eksik yol metni ve 'diger' isletme turu yedekten (tohum) tamamlanir."""
    def each(kind, fn):
        out = []
        for key, a in rows.get(kind, []):
            try:
                out.append(fn(key, a))
            except (ValueError, KeyError, TypeError) as e:
                log.warning("katalog: %s/%s atlandi (%s)", kind, key, e)
        return out

    trades = tuple(each("trade", _trade))
    types = {t.key: t for t in each("service_type", _type)}
    journeys = {j.key: j for j in each("journey", _journey)}
    cats = {k: str(a.get("label")) for k, a in rows.get("place_category", []) if a.get("label")}
    if fallback:
        journeys = {**fallback.journeys, **journeys}
        if OTHER_TYPE not in types and OTHER_TYPE in fallback.types:
            types[OTHER_TYPE] = fallback.types[OTHER_TYPE]
    if OTHER_TYPE in types:  # 'Diğer' her zaman listenin sonunda
        types[OTHER_TYPE] = types.pop(OTHER_TYPE)
    return Catalog(trades, types, journeys, cats, source)


def _seed_rows(data: dict) -> dict[str, list[tuple[str, dict]]]:
    rows = {}
    for kind in KINDS:
        items = sorted(data.get(kind, []), key=lambda d: d.get("order", 0))
        rows[kind] = [(d["key"], {k: v for k, v in d.items() if k != "key"}) for d in items]
    return rows


def load_seed(path: Path = SEED_PATH) -> Catalog:
    return build(_seed_rows(json.loads(path.read_text(encoding="utf-8"))), "seed")


_SEED = load_seed()
_current: Catalog = _SEED


def current() -> Catalog:
    return _current


def set_current(c: Catalog | None) -> None:
    """Testler icin: None tohuma doner."""
    global _current
    _current = c or _SEED


# ---------------------------------------------------------------------------
# Veritabani
# ---------------------------------------------------------------------------
_SELECT = """SELECT kind, name, attributes FROM core.nodes
              WHERE owner_id IS NULL AND kind = ANY(%s) AND status = 'active'
              ORDER BY kind, (attributes ->> 'order')::numeric NULLS LAST, name"""


def rows_from(db_rows) -> dict[str, list[tuple[str, dict]]]:
    rows: dict[str, list[tuple[str, dict]]] = {}
    for r in db_rows:
        k, n, a = (r["kind"], r["name"], r["attributes"]) if isinstance(r, dict) else r
        rows.setdefault(k, []).append((n, a or {}))
    return rows


async def refresh(conn: AsyncConnection) -> Catalog:
    """Veritabanindaki etkin katalogu yukler. Katalog yoksa (006 yuklu degil) tohum kalir."""
    global _current
    try:
        async with conn.transaction():
            cur = await conn.execute(_SELECT, (list(KINDS),))
            rows = rows_from(await cur.fetchall())
    except (errors.UndefinedTable, errors.InsufficientPrivilege) as e:
        log.warning("katalog veritabanindan okunamadi, tohum kullaniliyor: %s", e)
        return _current
    if not rows.get("trade") or not rows.get("service_type"):
        if _current.source != "seed":
            log.warning("veritabaninda etkin katalog yok; tohum dosyasi kullaniliyor (006_catalog.sql yuklu mu?)")
        _current = _SEED
        return _current
    _current = build(rows, "db", fallback=_SEED)
    return _current


def refresh_sync(database_url: str) -> Catalog:
    """Komut satiri araclari (ETL) icin senkron yukleme."""
    global _current
    try:
        with psycopg.connect(database_url) as c:
            rows = rows_from(c.execute(_SELECT, (list(KINDS),)).fetchall())
    except psycopg.Error as e:
        log.warning("katalog veritabanindan okunamadi, tohum kullaniliyor: %s", e)
        return _current
    if rows.get("trade"):
        _current = build(rows, "db", fallback=_SEED)
    return _current


def slug(text: str) -> str:
    """Onerilen tur icin anahtar: katlanmis, a-z0-9_ ("Akvaryum bakımı" -> "akvaryum_bakimi")."""
    s = re.sub(r"[^a-z0-9]+", "_", fold(text)).strip("_")[:39]
    return s if re.match(r"^[a-z][a-z0-9_]{1,38}$", s) else ""


async def propose(conn: AsyncConnection, kind: str, label: str, ref: str, example: dict) -> None:
    """Katalogda olmayan bir turu ONERI olarak kaydeder (gizli, 'proposed'). Ayni anahtar tekrar
    onerilirse sayaci artar. Etkin bir tur zaten varsa hicbir sey yapilmaz. Hata akisi bozmaz."""
    key = slug(label)
    if kind not in ("trade", "service_type") or not key:
        return
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.catalog_propose(%s, %s, %s, %s, %s)",
                               (kind, key, label[:80], ref[:80], Jsonb(example)))
    except psycopg.Error as e:  # 006 yuklu degil ya da gecersiz oneri: akis bozulmaz
        log.info("katalog onerisi kaydedilmedi (%s/%s): %s", kind, key, e)
