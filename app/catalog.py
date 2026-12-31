"""Platform katalogu: turler (urun/hizmet/isletme), ust kategoriler, yol metinleri, kategori adlari.

Katalog bir KAPI degil, IPUCUDUR. Bilinen bir tur varsa hazir bilgiyle hizli ilerlenir (model cagrilmaz);
yoksa model turu o anda kurar (app/agent/typebuild.py) ve tur o kullanici icin hemen calisir.
Turler kodda degil, `core.nodes` icinde sahipsiz (owner_id NULL) platform dugumleridir (006, 009):

  kind='type'           tur. Ust kategoriler de turdur; bag `parents` ile (birden cok ust olabilir).
                        Talep metni kokleri (words), Overture kategorileri (overture), hazir sunulanlar
                        (offerings), yetenekler (capabilities: booking, ...), kademe (tier),
                        kalem alanlari (fields) ve kalem adi kokleri (item_words); bkz. "Kalem alanlari".
  kind='journey'        yol (get_service, booking, ...) metinleri; yollarin kendisi koddadir
  kind='place_category' Overture kategorisinin Turkce adi

Kademe (attributes.tier):
  seed     tohumdan gelir                        -> bellekte, herkese hazir liste
  shared   en az 5 farkli kullanici kullandi     -> bellekte, herkese hazir liste
  emerging modelin yeni kurdugu tur              -> kuranin isinde hemen calisir; ayni turu isteyen
                                                    baskasi da kullanir (benzerlikle bulunur), sayac artar
Ortak listeye gecis kendiliginden olur (core.type_use); yonetici istedigi turu arsivler.

Kalem alanlari (fields, 045): sayfadaki bir urun/hizmetin turune gore sorulan ozellikler. Konutta oda sayisi
ve metrekare, giyimde beden ve renk, otomobilde yil ve kilometre. Alanlar kodda degil turun kaydindadir
ve ust turden miras gelir (cocuk ayni id ile ustunu ezer). Bir alan: {id, label, type, unit?, options?};
type: text | number | choice (tek) | multi (cok). options yalniz oneridir: isletme listede olmayani da
yazar. Bilinmeyen tur icin alanlari model onerir (typebuild), cekirdek denetler. item_words: sayfadaki
kalem adindan ("Slim fit gömlek") turu bulan kokler (talep yonlendirmesindeki words'ten ayri).

Arama motoru tipi (schema_org, 051): isletme sayfasinin yapilandirilmis verisindeki schema.org alt tipi
("HairSalon", "Plumber"). Turun kendisinde yoksa ustlerinden gelir, hicbirinde yoksa LocalBusiness (app/seo.py).

Meslek kisitlari (closed, 107; meslek kanunlari): kanunun ucret duyurusunu ya da reklami yasakladigi mesleklerde hangi
yuzeylerin kapali oldugu turun kaydindadir; ustteki kisit alt turde de gecerlidir, alt tur onu yalniz `open` ile acar (closed_in). `closed_why`: sahibine
gosterilen neden, `license`: yayindan once istenen belge ya da sicil numarasi ({label, hint, doc, by, url, check}; 138: doc belgenin
adi, by veren kurum, url resmi sorgu adresi, check kanun belge dogrulanmadan yayini yasakliyor). Meslek adi kodda gecmez.

Okuma: acilista ve her REFRESH_SECONDS saniyede bir seed+shared turler bellege yuklenir; emerging turler
ihtiyac aninda tek tek okunur (`fetch`) ve sinirli bir onbellekte tutulur. Senkron kod (`trade_for`,
`guess_type`) bellekteki kopyayi kullanir. Veritabaninda katalog yoksa `db/seed/catalog.json` kullanilir.
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path

import psycopg
from psycopg import AsyncConnection, errors

from app.places.tr import fold, tr_lower

log = logging.getLogger("n3.catalog")

SEED_PATH = Path(__file__).resolve().parent.parent / "db" / "seed" / "catalog.json"
KINDS = ("type", "journey", "place_category")
REFRESH_SECONDS = 300
# `routes` alani olmayan tur kayitlari (009 tohumu ve 036 oncesi modelin kurdugu turler) hizmet turudur:
# hizmet almak ve randevu. Bu bir sektor listesi degil, eski kayit bicimin anlamidir; yeni turler (typebuild)
# gecerli olduklari islemleri `routes` ile acikca tasir (036). Tur baglanan islemler: actions.is_typed.
SERVICE_ROUTES = frozenset({"get_service", "booking"})
OTHER_TYPE = "diger"   # randevu sayfasi: tur belirlenemedi (model kapali ya da yanit yok)
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_EXTRA_MAX = 2000      # bellekteki emerging tur onbellegi
# Hizmet sureleri (dk): randevu formu ve modelin onerdigi hazir hizmetler bu degerlere yuvarlanir
MINUTES = (10, 15, 20, 30, 40, 45, 60, 75, 90, 120, 150, 180, 240)
# Kalem alanlari (045): veritabanindaki core.type_fields_check ile ayni sinirlar
FIELD_TYPES = ("text", "number", "choice", "multi")
FIELD_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
MAX_FIELDS = 12          # bir turun kendi alanlari
MAX_ALL_FIELDS = 16      # mirasla birlikte
MAX_FIELD_OPTIONS = 24
# Arama motorlarinda gorunurluk (094): turun tanimindan gelir, koda sabitlenmez.
#   default  yayindaki kayit sahibine ayrica sorulmadan dizine acilir
#   consent  sahibi yayinlarken acikca isaretlerse acilir (kisinin kendini ya da evini anlatan talepler)
#   never    hic acilmaz; giris sayfasi da yoktur (saglik, siyasi gorev, dernek gibi ozel nitelikli turler)
SEARCH_POLICIES = ("default", "consent", "never")
# Turun kapatabildigi yuzeyler (107): teklif toplamak ve ilan vermek, fiyat yazmak (indirim ve kapora dahil), sponsorlu
# yer ve tanitim, puan ve yorum, platformun bu meslekten ucret almasi. core.type_closed ile ayni liste.
CLOSABLE = ("quote", "price", "sponsor", "review", "fee")
SCHEMA_ORG_RE = re.compile(r"^[A-Z][A-Za-z]{2,40}$")   # schema.org tip adi (051; core.catalog_check ile ayni)


@dataclass(frozen=True)
class FieldDef:
    """Bir kalem alani: "Oda sayısı" (choice: 1+1, 2+1...), "Metrekare" (number, m²), "Beden" (multi)."""
    id: str
    label: str
    type: str = "text"
    unit: str | None = None
    options: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "type": self.type,
                **({"unit": self.unit} if self.unit else {}), **({"options": list(self.options)} if self.options else {})}


@dataclass(frozen=True)
class Type:
    key: str
    label: str
    parents: tuple[str, ...] = ()
    words: tuple[str, ...] = ()            # talep metninde aranan kokler (katlanmis)
    cats: tuple[str, ...] = ()             # Overture: dogrudan o isi yapan isletmeler
    near: tuple[str, ...] = ()             # Overture: genis kategoriler, yalniz adda name_words gecerse
    name_words: tuple[str, ...] = ()
    avoid: tuple[str, ...] = ()            # adda geciyorsa elenir
    places_set: bool = False               # isletme kategorisi belirlenmis ("uyan yok" da olabilir; agent/typeplaces.py)
    # Isleme ozel kategoriler ve listede gorunen ad: rent -> (("car_rental_service",), "oto kiralama")
    route_places: dict[str, tuple[tuple[str, ...], str | None]] = field(default_factory=dict, hash=False)
    cat_names: dict[str, str] = field(default_factory=dict, hash=False)   # kategorinin gorunen adi (karsi taraf, 102)
    places_by_model: bool = False          # kategoriyi model secti: alt turun kendi secimini engellemez
    routes: frozenset[str] = SERVICE_ROUTES
    search_label: str | None = None        # yerel isletme listesinde gorunen ad ("kuaför / berber")
    business_words: tuple[str, ...] = ()   # isletme sahibinin cumlesinden tur tahmini
    offerings: tuple[tuple[str, int], ...] = ()   # hazir sunulanlar (ad, sure dk)
    capabilities: frozenset[str] = frozenset()
    guess_rank: int = 1000
    business_order: int | None = None
    tier: str = "seed"
    audience: str | None = None            # sayfaya gelenlerin adi ("Vatandaslar", "Uyeler"); yoksa genel ad
    fields: tuple[FieldDef, ...] = ()      # kalem alanlari (yalniz kendi; miras icin fields_for)
    item_words: tuple[str, ...] = ()       # kalem adindan tur bulma kokleri (katlanmis)
    units: dict[str, str] = field(default_factory=dict, hash=False)   # hazir sunulanin birimi: katlanmis ad -> birim (083)
    unit: str | None = None                # bu turden bir kalemin birimi (083): zeytinyagi -> litre
    goods: dict[str, bool] = field(default_factory=dict, hash=False)  # hazir sunulan urun mu (084): katlanmis ad -> evet/hayir
    by_model: bool = False                 # turu model tanimladi: kokleri insan denetiminden gecmedi (kind_for)
    schema_org: str | None = None          # arama motoru (schema.org) alt tipi: "HairSalon", "Plumber" (051)
    search: str | None = None              # arama motorlari: default | consent | never; yoksa ustten (094)
    # Islem basina dogal cumle (095): {"buy": "Ev almak istiyorum", "sell_asset": "Evimi satmak istiyorum"}. Tur adi
    # ile islemin kalibi her turde dogru cumle kurmaz ("Konaklama satmak"); alim, satim ve kiralama ornegi ve giris
    # sayfasi dugmesi yalniz burada cumlesi olan islem icin cikar.
    say: dict[str, str] = field(default_factory=dict, hash=False)
    # Ilanin yuzu (097), ustlerden miras (listing_for): face (kaydin duzeni: "product"), name (adin basina gelen alanlar),
    # fields (yalniz ilanda sorulan ek alanlar; isletme sayfasindaki kaleme girmez), nouns (genel ad yerine sorulan urun adlari), options (alicinin sececegi alanlar), condition (durum alani + schema.org)
    listing: dict = field(default_factory=dict, hash=False)
    closed: frozenset[str] = frozenset()   # bu meslekte kapali yuzeyler (107); miras icin closed_in
    opened: frozenset[str] = frozenset()   # ustundeki turun kapattigindan bu turde acik olan (131)
    closed_why: str | None = None          # neden (sahibine gosterilir)
    license: dict = field(default_factory=dict, hash=False)   # {"label": "Baro sicil numarası", "hint": "..."}; miras icin license_for
    # Giris sayfasi kurali (111): "content" -> sayfa acilir, Google'a yalniz icerik gelince girer; tur listelerinde
    # gorunmez (resmi sozlukten gelen turler). Yoksa sayfa her zaman dizindedir.
    pages: str | None = None

    def allows(self, kind: str | None) -> bool:
        """Islem bu turde gecerli mi; `like` tasiyan islem (140) benzedigi islemin gecerli oldugu her turde gecerlidir."""
        from app import actions  # dongusel ice aktarmayi onler

        return kind in self.routes or bool((a := actions.get(kind)) and a.like in self.routes) or open_action(kind)

    @property
    def services(self) -> tuple[tuple[str, int], ...]:
        return self.offerings

    @property
    def local_label(self) -> str:
        return self.search_label or self.label


Trade = Type   # eski ad: is turu (talep tarafi)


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
    # Giris sayfasi (094): isi baslatan cumle ("{tur} arıyorum") ve dugme adi ("Teklif topla"). Yoksa bu yol
    # giris sayfasindan baslatilmaz.
    start: str | None = None
    start_label: str | None = None
    # Arama basligi ve aciklamasi: {order, verbs, ask, line} (bkz. _search_words). Yoksa dugme adi kullanilir.
    search: dict = field(default_factory=dict)


_JOURNEY_FIELDS = ("label", "confirm_label", "consequence", "pick_title", "pick_purpose", "wa_text",
                   "provider_subtitle", "price_label", "when_label")


@dataclass(frozen=True)
class Catalog:
    types: dict[str, Type]             # seed + shared, katalog sirasiyla
    journeys: dict[str, Journey]
    cat_labels: dict[str, str]
    source: str = "seed"
    trades: tuple[Type, ...] = field(init=False)      # talep metninden secilebilen turler (words var)
    business: tuple[Type, ...] = field(init=False)    # randevu sayfasi listesi
    all_categories: frozenset[str] = field(init=False)
    named: frozenset[str] = field(init=False)         # turlerin kendi kaydinda adi gecen islemler (open_action)

    def __post_init__(self) -> None:
        ts = tuple(self.types.values())
        object.__setattr__(self, "trades", tuple(t for t in ts if t.words))
        biz = sorted((t for t in ts if "booking" in t.capabilities),
                     key=lambda t: (t.business_order is None, t.business_order or 0))
        object.__setattr__(self, "business", tuple(biz))
        object.__setattr__(self, "named", SERVICE_ROUTES | frozenset(r for t in self.types.values() for r in t.routes))
        object.__setattr__(self, "all_categories", frozenset(c for t in ts for c in t.cats + t.near))

    @property
    def by_key(self) -> dict[str, Type]:
        return self.types


# ---------------------------------------------------------------------------
# Satirlardan katalog kurma (tohum dosyasi ve veritabani ayni bicimi kullanir)
# ---------------------------------------------------------------------------
def _strs(v) -> tuple[str, ...]:
    return tuple(str(x) for x in v) if isinstance(v, list) else ()


def _folded(v) -> tuple[str, ...]:
    return tuple(fold(w) for w in _strs(v) if fold(w))


MONEY_UNITS = frozenset({"tl", "try", "lira"})
UNIT_MAX = 12
_UNIT = re.compile(r"(?:[1-9]\d{0,3} )?[^\W\d_]{1,10}[²³]?(?: [^\W\d_]{1,8})?")


def clean_unit(v, known=()) -> str | None:
    """Fiyat birimi: "KG" -> "kg", "m2" -> "m²", "yarım gün", "100 gr". Bilinen birimin yazimi kullanilir. Para birimi,
    baglanti ve uzun yazi birim olamaz (None). Kural core.unit_ok (031) ile ayni."""
    t = " ".join(tr_lower(str(v or "")).split()).lstrip("/ ")
    t = re.sub(r"^(\d+)(?=[^\W\d_])", r"\1 ", re.sub(r"\b(k?m|cm)([23])\b", lambda m: m[1] + "²³"[int(m[2]) - 2], t))
    if not t or len(t) > UNIT_MAX or not _UNIT.fullmatch(t) or set(fold(t).split()) & MONEY_UNITS:
        return None
    return next((u for u in known if u == t or fold(u) == fold(t) and u[-1] not in "²³" and t[-1] not in "²³"), t)


def unit_words_match(name: str | None, words: dict[str, tuple[str, ...]]) -> str | None:
    """Kalem adindaki sozcuge gore birim (islem kaydindaki setup.unit_words, 083); en uzun kok kazanir."""
    t = f" {fold(name)} "
    hits = [(len(w), u) for u, ws in words.items() for w in ws if _stem_in(w, t)]
    return max(hits, key=lambda h: h[0])[1] if hits else None


def offering_units(v) -> dict[str, str]:
    """Hazir sunulanlarin birimleri (083): katlanmis ad -> birim."""
    return {fold(s["name"]): u for s in v or [] if (u := clean_unit(s.get("unit")))}


def offering_goods(v) -> dict[str, bool]:
    """Hazir sunulan alinip satilan bir sey mi, yapilan is mi (084); yazilmamissa kayitta yoktur."""
    return {fold(s["name"]): s["goods"] for s in v or [] if isinstance(s.get("goods"), bool)}


def offerings_of(v) -> tuple[tuple[str, int], ...]:
    out = []
    for s in v or []:
        name, mins = " ".join(str(s["name"]).split()), int(s["minutes"])
        if not 2 <= len(name) <= 40 or not 5 <= mins <= 480:
            raise ValueError(f"gecersiz hizmet: {s}")
        out.append((name, mins))
    return tuple(out)


def _short(v, n: int) -> str:
    t = " ".join(str(v or "").split())
    if not 1 <= len(t) <= n or re.search(r"(https?://|www\.|<|>)", t, re.IGNORECASE):
        raise ValueError(f"gecersiz metin: {t[:40]}")
    return t


def field_of(f: dict) -> FieldDef:
    """Tek alan; gecersizse ValueError (veritabanindaki core.type_fields_check ile ayni kural)."""
    if not isinstance(f, dict) or not FIELD_ID_RE.match(str(f.get("id") or "")):
        raise ValueError(f"gecersiz alan: {f}")
    typ = f.get("type") or "text"
    if typ not in FIELD_TYPES:
        raise ValueError(f"gecersiz alan turu: {typ}")
    opts = f.get("options") or []
    if not isinstance(opts, list) or len(opts) > MAX_FIELD_OPTIONS:
        raise ValueError("secenekler gecersiz")
    seen, clean = set(), []
    for o in opts:
        o = _short(o, 30)
        if fold(o) not in seen:
            seen.add(fold(o))
            clean.append(o)
    if typ in ("choice", "multi") and not clean:
        raise ValueError(f"{f['id']}: secimli alanda en az bir secenek olmali")
    unit = _short(f["unit"], 10) if f.get("unit") else None
    return FieldDef(id=f["id"], label=_short(f.get("label"), 30), type=typ, unit=unit,
                    options=tuple(clean) if typ != "number" else ())


def fields_of(v) -> tuple[FieldDef, ...]:
    """Turun kendi alanlari. Bozuk alan atlanir (veritabani kurali zaten reddeder; bu ikinci kilit)."""
    out: dict[str, FieldDef] = {}
    for f in (v if isinstance(v, list) else [])[:MAX_FIELDS]:
        try:
            fd = field_of(f)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("katalog: alan atlandi (%s)", e)
            continue
        out.setdefault(fd.id, fd)
    return tuple(out.values())


def make_type(key: str, a: dict) -> Type:
    if not KEY_RE.match(key) or not str(a.get("label") or "").strip():
        raise ValueError("anahtar ve label zorunlu")
    o = a.get("overture") if isinstance(a.get("overture"), dict) else {}
    bo = a.get("business_order")
    return Type(
        key=key, label=str(a["label"]).strip(), parents=tuple(p for p in _strs(a.get("parents")) if p != key),
        words=_folded(a.get("words")), cats=_strs(o.get("cats")), near=_strs(o.get("near")),
        name_words=_folded(o.get("name_words")), avoid=_folded(o.get("avoid")), places_set="overture" in a, places_by_model=o.get("by") == "model",
        route_places={str(k): (_strs(v.get("cats")), str(v["label"]) if v.get("label") else None)
                      for k, v in (o.get("routes") or {}).items() if _strs(v.get("cats"))},
        routes=frozenset(_strs(a.get("routes"))) or SERVICE_ROUTES,
        search_label=str(a["search_label"]) if a.get("search_label") else None,
        business_words=_folded(a.get("business_words")), offerings=offerings_of(a.get("offerings")),
        units=offering_units(a.get("offerings")), unit=clean_unit(a.get("unit")),
        goods=offering_goods(a.get("offerings")), by_model=(a.get("origin") or {}).get("by") == "model",
        capabilities=frozenset(_strs(a.get("capabilities"))), guess_rank=int(a.get("guess_rank", 1000)),
        business_order=int(bo) if bo is not None else None, tier=str(a.get("tier") or "seed"),
        audience=str(a["audience"]).strip()[:30] if a.get("audience") else None,
        fields=fields_of(a.get("fields")), item_words=_folded(a.get("item_words")),
        schema_org=_schema_org(a.get("schema_org")),
        search=a["search"] if a.get("search") in SEARCH_POLICIES else None,
        say={str(k): str(v).strip()[:80] for k, v in (a.get("say") or {}).items()
             if isinstance(v, str) and v.strip()} if isinstance(a.get("say"), dict) else {},
        listing=_listing_face(a.get("listing")),
        closed=frozenset(x for x in _strs(a.get("closed")) if x in CLOSABLE),
        opened=frozenset(x for x in _strs(a.get("open")) if x in CLOSABLE),
        closed_why=str(a["closed_why"]).strip()[:200] or None if a.get("closed_why") else None,
        license=_license(a.get("license")),
        pages="content" if a.get("pages") == "content" else None)


def _license(v) -> dict:
    """Sicil numarasi alani; etiketi olmayan tanim yok sayilir."""
    if not isinstance(v, dict) or not str(v.get("label") or "").strip():
        return {}
    out = {k: str(v[k]).strip()[:80] for k in ("label", "hint", "doc", "by", "url") if v.get(k)}
    if not out.get("url", "https://").startswith("https://"):
        out.pop("url")
    return {**out, **({"check": True} if v.get("check") is True else {})}


FACES = ("product",)


def _listing_face(v) -> dict:
    """Ilan yuzu tanimi; bozuk parca yok sayilir (ilan bugunku genel duzeninde gorunur)."""
    if not isinstance(v, dict):
        return {}
    out: dict = {k: _strs(v[k])[:10] for k in ("name", "options", "nouns") if isinstance(v.get(k), list)}
    if v.get("face") in FACES:
        out["face"] = v["face"]
    if f := fields_of(v.get("fields")):
        out["fields"] = f
    c = v.get("condition")
    if isinstance(c, dict) and isinstance(c.get("field"), str) and isinstance(c.get("schema"), dict):
        out["condition"] = {"field": c["field"], "schema": {fold(str(k)): str(x) for k, x in c["schema"].items()
                                                              if SCHEMA_ORG_RE.match(str(x))}}
    return out


def _schema_org(v) -> str | None:
    """schema.org yerel isletme alt tipi; bicimi bozuksa yok sayilir (ustten ya da LocalBusiness)."""
    return v if isinstance(v, str) and SCHEMA_ORG_RE.match(v) else None


def _search_words(v) -> dict:
    """Yolun Google'daki sozleri (seed journey.search): verbs baslikta ("randevu al"), ask aciklamanin sorusu
    ("{yerde} {tur} {mi} arıyorsun?"), line ne yapilacagi. Bozuk parca yok sayilir."""
    if not isinstance(v, dict):
        return {}
    out: dict = {"verbs": [x[:30] for x in _strs(v.get("verbs"))[:4]]} if isinstance(v.get("verbs"), list) else {}
    if isinstance(v.get("order"), int):
        out["order"] = v["order"]
    if isinstance(v.get("ask"), str) and not re.sub(r"\{(yerde|tur|mi)\}", "", v["ask"]).count("{"):
        out["ask"] = v["ask"].strip()[:80]
    if isinstance(v.get("line"), str) and v["line"].strip():
        out["line"] = v["line"].strip()[:100]
    return out


def _journey(key: str, a: dict) -> Journey:
    missing = [f for f in _JOURNEY_FIELDS if not a.get(f)]
    if missing:
        raise ValueError(f"eksik alan: {missing}")
    start = str(a["start"]).strip()[:80] if a.get("start") and "{tur}" in str(a["start"]) else None
    return Journey(key, *(str(a[f]) for f in _JOURNEY_FIELDS), note=a.get("note") or None,
                   start=start, start_label=str(a["start_label"]).strip()[:30] if start and a.get("start_label") else None,
                   search=_search_words(a.get("search")))


def build(rows: dict[str, list[tuple[str, dict]]], source: str, fallback: Catalog | None = None) -> Catalog:
    """rows: tur -> [(anahtar, nitelikler)] (siraya gore). Bozuk satir atlanir ve gunluge yazilir;
    eksik yol metni yedekten (tohum) tamamlanir."""
    def each(kind, fn):
        out = []
        for key, a in rows.get(kind, []):
            try:
                out.append(fn(key, a))
            except (ValueError, KeyError, TypeError) as e:
                log.warning("katalog: %s/%s atlandi (%s)", kind, key, e)
        return out

    types = {t.key: t for t in each("type", make_type)}
    journeys = {j.key: j for j in each("journey", _journey)}
    cats = {k: str(a.get("label")) for k, a in rows.get("place_category", []) if a.get("label")}
    if fallback:
        # arama sozleri kayitta yoksa tohumdan (eski kurulum: ayrica migration gerekmez, kayittaki deger ezilmez)
        journeys = {k: replace(j, search=fallback.journeys[k].search)
                    if not j.search and k in fallback.journeys else j for k, j in journeys.items()}
        journeys = {**fallback.journeys, **journeys}
        cats = {**fallback.cat_labels, **cats}
    return Catalog(types, journeys, cats, source)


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
_extra: OrderedDict[str, Type] = OrderedDict()   # veritabanindan tek tek okunan emerging turler
_revision = 0                                    # bellekteki tek tur degisince artar (tam yenileme _current'i degistirir)


def current() -> Catalog:
    return _current


def stamp() -> tuple[Catalog, int]:
    """Katalogdan turetilen onbelleklerin (or. directory.said) gecerlilik damgasi."""
    return _current, _revision


def set_current(c: Catalog | None) -> None:
    """Testler icin: None tohuma doner (onbellek de bosalir)."""
    global _current, _revision
    _current = c or _SEED
    _revision += 1
    _extra.clear()


def remember(t: Type) -> Type:
    global _revision
    _revision += 1
    _extra[t.key] = t
    _extra.move_to_end(t.key)
    while len(_extra) > _EXTRA_MAX:
        _extra.popitem(last=False)
    return t


def get(key: str | None) -> Type | None:
    """Bellekteki tur (seed/shared ya da daha once okunmus emerging)."""
    if not key:
        return None
    return _current.types.get(key) or _extra.get(key)


def search_policy(key: str | None) -> str:
    """Turun arama politikasi: kendisinde yoksa en yakin ustunden. Hicbirinde yoksa ve turun ya da ustlerinin
    adi ozel nitelikli bir konuya isaret ediyorsa (saglik, siyasi gorev, dernek; split.sensitive_category) never:
    yonetici sonradan "Psikolog" gibi bir tur eklerse acikca default demeden aramaya acilmaz. Gerisi default."""
    from app.agent.split import sensitive_category  # dongusel ice aktarmayi onler

    ks = path(key)
    for k in ks:
        if (t := get(k)) is not None and t.search:
            return t.search
    if any((t := get(k)) is not None and sensitive_category(t.label) for k in ks):
        return "never"
    return "default"


def open_action(kind: str | None) -> bool:
    """Tur baglanan ama hicbir turun adini yazmadigi islem (141; ters ihale, sohbette yeni kurulan islem): butun urun ve hizmet
    turlerine aciktir. Turlerin kendi listesi yalniz orada yazan islemleri birbirinden ayirir."""
    from app import actions

    a = actions.get(kind)
    return bool(a and a.typed and not a.like and a.key not in _current.named)


def closed_in(key: str | None) -> frozenset[str]:
    """Turun kapali yuzeyleri: kendisininki ve butun ustlerininki. Ustunun kapattigini alt tur yalniz kendi kaydindaki `open` ile
    acar (131); yazmayan tur, yeni acilan da, butun kisitlari alir. Veritabanindaki karsiligi: core.type_closed."""
    out: set[str] = set()
    todo, seen = [(key, frozenset())] if key else [], set()
    while todo and len(seen) < 40:
        k, opened = todo.pop(0)
        t = get(k)
        if t is None or (k, opened) in seen:
            continue
        seen.add((k, opened))
        out |= t.closed - opened
        todo += [(p, opened | t.opened) for p in t.parents]
    return frozenset(out)


def closed_why(key: str | None) -> str | None:
    return next((t.closed_why for k in path(key) if (t := get(k)) is not None and t.closed_why), None)


def license_for(key: str | None) -> dict:
    """Yayindan once istenen sicil numarasinin adi ve ornegi; istenmiyorsa bos."""
    return next((t.license for k in path(key) if (t := get(k)) is not None and t.license), {})


def path(key: str | None) -> list[str]:
    """Tur ve tum ustleri (genisligine), dongusuz: berber -> [berber, kuafor, kisisel_bakim]."""
    out: list[str] = []
    queue = [key] if key else []
    while queue and len(out) < 20:
        k = queue.pop(0)
        if k in out:
            continue
        out.append(k)
        t = get(k)
        queue += list(t.parents) if t else []
    return out


def fields_for(key: str | None) -> list[FieldDef]:
    """Turun kalem alanlari, ustlerden miras: once en genel ustun alanlari, sonra cocugunki. Cocuk ayni
    id'li alani ezer (sirasi ustteki yerinde kalir). giyim (beden, renk) -> gomlek (+ yaka)."""
    out: dict[str, FieldDef] = {}
    for k in reversed(path(key)):
        t = get(k)
        for f in t.fields if t else ():
            out[f.id] = f
    return list(out.values())[:MAX_ALL_FIELDS]


def listing_for(key: str | None) -> dict:
    """Turun ilan yuzu, ustlerden miras: cocugun yazdigi parca ustunkini ezer. face_label: yuzu tanimlayan turun adi."""
    out: dict = {}
    for k in reversed(path(key)):
        if t := get(k):
            out |= {**t.listing, **({"fields": tuple({f.id: f for f in (*out.get("fields", ()), *t.listing["fields"])}.values())}
                                    if t.listing.get("fields") else {})}
            if t.listing.get("face"):
                out["face_label"] = t.label
    return out


def listing_fields(key: str | None) -> list[FieldDef]:
    """Ilanda sorulan alanlar: turun kalem alanlari, sonra yalniz ilana ait olanlar (or. teslimat)."""
    out = {f.id: f for f in fields_for(key)}
    for f in listing_for(key).get("fields", ()):
        out.setdefault(f.id, f)
    return list(out.values())[:MAX_ALL_FIELDS]


# Kisa kokten sonra gelebilen cekim ekleri (katlanmis): cogul, iyelik, hal. "montlar", "odasi", "bagin" evet;
# "montaj", "odak", "baglanti" hayir.
_INFLECT = re.compile(r"(?:l[ae]r)?(?:[iu]?m(?:[iu]z)?|[iu]?n(?:[iu]z)?|s?[iu])?(?:n?[iu]n|[nysd]?[aeiu]|n?[dt][ae]n?|y?l[ae])?")
SHORT_STEM = 4      # bu uzunluga kadar olan kokte yalniz cekim eki kabul edilir


def _stem_in(stem: str, t: str, *, strict: bool = False) -> bool:
    """Katlanmis metinde (basi sonu bosluklu) kok bir sozcugun basinda mi? Kisa kok (ya da strict) yalniz cekim
    ekiyle uzayabilir: "mont" -> "montlar" evet, "montaj" hayir."""
    i = t.find(f" {stem}")
    while i >= 0:
        rest = t[i + 1 + len(stem):].split(" ", 1)[0]
        if not rest or (len(stem) > SHORT_STEM and not strict) or _INFLECT.fullmatch(rest):
            return True
        i = t.find(f" {stem}", i + 1)
    return False


def matches(text: str | None) -> list[Type]:
    """Metne uyan turler (model cagrilmaz): talep kokleri, isletme kokleri ya da turun adi; en uzun kok once."""
    t = f" {fold(text)} "
    out = []
    for ty in {**_extra, **_current.types}.values():
        stems = [s for s in {*ty.words, *ty.business_words, fold(ty.label)} if s and _stem_in(s, t)]
        if stems:
            out.append((-max(map(len, stems)), ty.guess_rank, ty.key, ty))
    return [x[3] for x in sorted(out, key=lambda x: x[:3])]


def is_service(name: str | None) -> bool:
    """Kalem bir seye yapilan is mi ("Kombi bakım montaj", "Araba yıkama")? Sozcukler sektorden bagimsizdir ve
    veridedir (db/seed/chat_hints.json, service_words). Hizmette stok, kiralik adet ve urunun alanlari sorulmaz."""
    from app.lexicon import HINTS

    t = f" {fold(name)} "
    return any(_stem_in(fold(w), t, strict=True) for w in HINTS.service_words)


_heads: tuple[Catalog | None, frozenset[str]] = (None, frozenset())


def _shared_heads() -> frozenset[str]:
    """Birden cok turun adinda ortak olan tamlama basi: "tadilat ustası" ve "... ustası" -> "ustasi". Hangi is oldugunu soylemez.
    Liste yazilmaz, katalogdaki adlardan cikar."""
    global _heads
    if _heads[0] is not _current:
        n = Counter(p.split()[-1] for p in {p for t in _current.types.values() for p in _parts(t.label) if " " in p})
        _heads = (_current, frozenset(w for w, k in n.items() if k > 1))
    return _heads[1]


def _parts(label: str) -> list[str]:
    return [f for x in re.split(r" ve |[,/]", label) if (f := fold(x).strip())]


def names_type(ty: Type, stem: str) -> bool:
    """Bu sozcuk tek basina turu soyler mi. Pek cok turde gecen soz soylemez: "tadilat ustası"ndaki "usta" bisikletini tamir
    ettireni tadilatciya baglamaz. Modelin tanimladigi turun sozcukleri ayrica denetimden gecmedi: "Telefon tamiri" turune yazilmis
    "tamir" ya da "kırık" telefonu soylemez; turun adini ayirt eden sozcuk ("telefon") ya da birden cok sozcuklu, yalniz is adi
    olmayan bir soz gerekir."""
    common = _shared_heads()
    # Satilabilen seyin adinda tamlama basi seyin kendisidir ("cep telefonu"); iste ise isi yapanin genel adidir
    heads = {p.split()[-1] for p in _parts(ty.label) if " " in p} & common if "sell_asset" not in ty.routes else set()
    own = {w for p in _parts(ty.label) for w in p.split()}

    def near(w: str, words: set[str]) -> bool:
        return any(m.startswith(w) or len(m) > 2 and w.startswith(m) for m in words)

    if " " not in stem and near(stem, heads) and not near(stem, own - heads):
        return False
    if not ty.by_model:
        return True
    mark = {w for w in own - heads if not is_service(w)} or own
    said = [w for w in stem.split() if mark == own or not is_service(w)]
    return len(said) > 1 or any(near(w, mark) for w in said if len(w) > 2)


def kind_for(name: str | None) -> Type | None:
    """Sayfadaki kalemin adindan tur (model cagrilmaz): item_words kokleri ya da turun adi; en uzun kok
    kazanir. Yalniz alani olan turler aday. "Slim fit gömlek" -> giyim, "3+1 daire" -> konut. Hizmet adinda
    satilabilen turler aday degildir: "Araba yıkama" bir otomobil degildir. Modelin tanimladigi turde kok ancak
    turun adiyla ortak sozcugu varsa sayilir: "tırnak" koku yazilmis "Kalıcı oje" turu "Protez tırnak"i ustlenmez."""
    t = f" {fold(name)} "
    if not t.strip():
        return None
    service = is_service(name)
    best, best_t = None, None
    for ty in [*_current.types.values(), *_extra.values()]:
        if service and "sell_asset" in ty.routes:
            continue
        own = fold(ty.label)
        stems = [w for w in ty.item_words if not ty.by_model or set(w.split()) & set(own.split())] + [own]
        for stem in stems:
            if stem and _stem_in(stem, t):
                score = len(stem)
                if (best is None or score > best) and fields_for(ty.key):
                    best, best_t = score, ty
    return best_t


def local_trade(key: str | None) -> Type | None:
    """Yerel isletme aramasinda kullanilacak tur: kendisi ya da Overture kategorisi olan en yakin ustu."""
    for k in path(key):
        t = get(k)
        if t and (t.cats or t.near):
            return t
    return None


# ---------------------------------------------------------------------------
# Veritabani
# ---------------------------------------------------------------------------
_SELECT = """SELECT kind, name, attributes FROM core.nodes
              WHERE owner_id IS NULL AND kind = ANY(%s) AND status = 'active'
                AND (kind <> 'type' OR attributes ->> 'tier' IN ('seed', 'shared') OR %s)
              ORDER BY kind, (attributes ->> 'order')::numeric NULLS LAST, name"""
_ONE = """SELECT name, attributes FROM core.nodes
           WHERE owner_id IS NULL AND kind = 'type' AND status = 'active' AND name = ANY(%s)"""


def rows_from(db_rows) -> dict[str, list[tuple[str, dict]]]:
    rows: dict[str, list[tuple[str, dict]]] = {}
    for r in db_rows:
        k, n, a = (r["kind"], r["name"], r["attributes"]) if isinstance(r, dict) else r
        rows.setdefault(k, []).append((n, a or {}))
    return rows


async def refresh(conn: AsyncConnection) -> Catalog:
    """Veritabanindaki seed+shared turleri yukler. Katalog yoksa (009 yuklu degil) tohum kalir."""
    global _current
    try:
        async with conn.transaction():
            cur = await conn.execute(_SELECT, (list(KINDS), False))
            rows = rows_from(await cur.fetchall())
    except (errors.UndefinedTable, errors.InsufficientPrivilege) as e:
        log.warning("katalog veritabanindan okunamadi, tohum kullaniliyor: %s", e)
        return _current
    if not rows.get("type"):
        if _current.source != "seed":
            log.warning("veritabaninda etkin tur yok; tohum dosyasi kullaniliyor (009_types.sql yuklu mu?)")
        _current = _SEED
        return _current
    _current = build(rows, "db", fallback=_SEED)
    for k in [k for k in _extra if k in _current.types]:
        _extra.pop(k)
    return _current


async def fetch(conn: AsyncConnection, key: str | None) -> Type | None:
    """Tur bellekte yoksa (emerging) veritabanindan okur; ustleri de getirir."""
    if not key or not KEY_RE.match(key):
        return None
    want, seen = [key], set()
    for _ in range(4):  # en cok 4 kat ust
        need = [k for k in want if not get(k) and k not in seen]
        if not need:
            break
        seen.update(need)
        try:
            async with conn.transaction():
                cur = await conn.execute(_ONE, (need,))
                found = await cur.fetchall()
        except psycopg.Error:
            break
        want = []
        for r in found:
            try:
                t = remember(make_type(r["name"], r["attributes"] or {}))
            except (ValueError, KeyError, TypeError):
                continue
            want += list(t.parents)
    return get(key)


async def reload(conn: AsyncConnection, key: str) -> Type | None:
    """Tek turu veritabanindan yeniden okur ve bellekteki kaydi degistirir (tam yenilemeyi beklemeden)."""
    global _revision
    try:
        async with conn.transaction():
            r = await (await conn.execute(_ONE, ([key],))).fetchone()
        t = make_type(r["name"], r["attributes"] or {}) if r else None
    except (psycopg.Error, ValueError, KeyError, TypeError):
        return None
    if t and key in _current.types:
        _current.types[key] = t
        _revision += 1
        return t
    return remember(t) if t else None


def refresh_sync(database_url: str) -> Catalog:
    """Komut satiri araclari (ETL) icin senkron yukleme; tum kademeler."""
    global _current
    try:
        with psycopg.connect(database_url) as c:
            rows = rows_from(c.execute(_SELECT, (list(KINDS), True)).fetchall())
    except psycopg.Error as e:
        log.warning("katalog veritabanindan okunamadi, tohum kullaniliyor: %s", e)
        return _current
    if rows.get("type"):
        _current = build(rows, "db", fallback=_SEED)
    return _current


def slug(text: str) -> str:
    """Tur anahtari: katlanmis, a-z0-9_ ("Akvaryum bakımı" -> "akvaryum_bakimi")."""
    s = re.sub(r"[^a-z0-9]+", "_", fold(text)).strip("_")[:39].rstrip("_")
    return s if KEY_RE.match(s) else ""
