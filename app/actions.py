"""Islem sozlugu (031, action_schema v1): cekirdek denklemin "n Islem" carpani, kodda degil veride.

Hangi islemler var (hizmet almak, satmak, randevu almak ...), sohbetten mi sayfadan mi acilir, hangi akisla
yurur, il + ilce ister mi, ise tur baglanir mi, hangi sonuclarla kapanir: hepsi `core.nodes` icinde sahipsiz
kind='action' dugumleridir. Kod yalniz uc ilkeli (tutma, ilerletme ve onay, deftere yazma) ve var olan
sohbet akislarini (FLOWS) bilir; yeni islem bu akislardan birini kullanan bir JSON kaydidir.

Okuma: katalogla ayni dongude (app/main.py, REFRESH_SECONDS) etkin islemler bellege yuklenir; senkron kod
bellekteki kopyayi kullanir. Veritabaninda sozluk yoksa (031 kurulmamis) `db/seed/actions.json` kullanilir.
Yonetici bir islemi kapatirsa o islem yeni islerde secilemez (model istemine de girmez).
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from psycopg import AsyncConnection, errors

from app.places.tr import fold

log = logging.getLogger("n3.actions")

SEED_PATH = Path(__file__).resolve().parent.parent / "db" / "seed" / "actions.json"
# Kodun bildigi sohbet akislari. Model yalniz bu akislardan birini kullanan islemi secebilir (talep yolu).
#   quote: kisilerden teklif/yanit toplanir · listing: ilan yayinlanir
#   plan:  kimlerle / ne zaman / nerede toplanir; onayla is sonucla kapanir (teklif ve ilan yok, 032)
#   record: islemin sorulariyla bilgi toplanir, ozet belge hazirlanir, is 'Hazirlandi' ile kapanir (061)
#   steps: is adimlara bolunur, sistem kendi adimini yapar, kalanini takip eder; hicbir kaliba uymayan is de yurur (137)
ROUTE_FLOWS = ("quote", "listing", "plan", "record", "steps")
#   catalog: tedarikcinin urun dosyasi baglanir, urunler ilan olur (116, app/supply). Islem listelerinde
#   ve modelin seceneklerinde yoktur (entry page): satici baglantisini yapistirinca ya da istegini yazinca acilir
FLOWS = (*ROUTE_FLOWS, "page_setup", "catalog")
# Yolu metni (catalog journey) olmayan yeni islem, akisinin varsayilan metnini kullanir.
FLOW_JOURNEY = {"quote": "get_service", "listing": "create_listing", "plan": "plan_event", "record": "record", "steps": "record"}
DEFAULT_COUNTERPART = "kişilerden"


@dataclass(frozen=True)
class PageSetup:
    """Sayfa kurulumunun verisi (081): kodda birim, saat, adim sirasi ya da sektor sozcugu yoktur."""
    steps: tuple[str, ...]
    units: tuple[str, ...]
    hours: dict                      # days, open, close, step, capacity, horizon_days, min_notice
    item_minutes: int
    words: dict[str, tuple[str, ...]]   # modul -> onu oneren kokler (katlanmis)
    unit_words: dict[str, tuple[str, ...]] = field(default_factory=dict)   # birim -> kalem adindaki kokler (083)


_HOURS = ("days", "open", "close", "step", "capacity", "horizon_days", "min_notice")


def _page_setup(d: dict) -> PageSetup:
    hours = {k: d["hours"][k] for k in _HOURS}
    if not d["steps"] or not d["units"] or not hours["days"] or hours["open"] >= hours["close"]:
        raise ValueError("sayfa kurulumu eksik")
    return PageSetup(tuple(str(x) for x in d["steps"]), tuple(str(x) for x in d["units"]), hours, int(d["item_minutes"]),
                     {str(k): tuple(fold(w) for w in v) for k, v in (d.get("module_words") or {}).items()},
                     {str(k): tuple(fold(w) for w in v) for k, v in (d.get("unit_words") or {}).items()})


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    side: str                       # demand | supply
    entry: tuple[str, ...]          # chat | page
    flow: str | None = None         # quote | listing | page_setup (yalniz sohbetten acilanlar)
    local: bool = False             # ozetten once il + ilce zorunlu
    typed: bool = False             # ise katalog turu baglanir
    counterpart: str | None = None  # "ustalardan"
    hint: str | None = None         # modele giden tanim
    steps: tuple[dict, ...] = ()
    after: tuple[dict, ...] = ()     # eslesmeden sonraki adimlar (035): [{id, label, confirm}]
    outcomes: tuple[str, ...] | None = None
    requirements: tuple[str, ...] = ()
    actors: tuple[str, ...] = ()
    risk: str = "normal"
    order: float = 1000
    doc: str | None = None          # belge akisinda belgenin adi (062; or. "Fatura")
    result: str | None = None       # basarili kapanisin adi (108; or. "Aidat toplandı"); yoksa 030 sozlugundeki ad
    share: dict | None = None        # islem ucreti (149): {price, who: roller, pays: sonuc -> kimden}
    doc_parts: tuple[str, ...] = ()  # belgenin parcalari (064): issuer | recipient | items
    choice: str | None = None       # "Ne yapmak istiyorsun?" kartindaki metin (078); yoksa label
    words: tuple[str, ...] = ()     # model yokken cumleden bu islemi bulan kokler (078)
    weak_words: tuple[str, ...] = ()  # yalniz guclu kok yoksa sayilan kokler ("almak")
    like: str | None = None         # turlerde bu islem gibi sayilir (140): "sell_asset" gecerliyse bu da gecerlidir
    side_words: tuple[str, ...] = ()  # isin eyleminde gecince isi bu islemin tarafina koyan kokler (100; "sat" -> supply)
    examples: tuple[str, ...] = ()  # ana ekranda dokunulan ornek cumleler (081)
    setup: PageSetup | None = None  # sayfa kurulumu (081; yalniz page_setup akisi)

    @property
    def route(self) -> bool:
        """Sohbetten talep olarak acilir ve model bu anahtari secebilir."""
        return "chat" in self.entry and self.flow in ROUTE_FLOWS


def make(key: str, a: dict) -> Action | None:
    """Bozuk kayit atlanir (veritabani kurali zaten denetler; bu yalniz ikinci kilit)."""
    try:
        entry = tuple(str(x) for x in a["entry"])
        flow = a.get("flow")
        if a["side"] not in ("demand", "supply") or not entry or (flow is not None and flow not in FLOWS):
            return None
        outs = a.get("outcomes")
        return Action(
            key=key, label=str(a["label"]), side=a["side"], entry=entry, flow=flow,
            local=bool(a.get("local")), typed=bool(a.get("typed")),
            counterpart=a.get("counterpart") or None, hint=a.get("hint") or None,
            steps=tuple(dict(s) for s in a.get("steps") or ()),
            after=tuple(dict(s) for s in a.get("after") or ()) if a.get("flow") == "quote" or any(s.get("bid") for s in a.get("steps") or ()) else (),
            outcomes=tuple(str(o) for o in outs) if outs else None,
            requirements=tuple(str(r) for r in a.get("requirements") or ()),
            actors=tuple(str(r) for r in a.get("actors") or ()),
            risk=str(a.get("risk") or "normal"), order=float(a.get("order") or 1000),
            result=str(a["result"]) if a.get("result") else None,
            doc=str(a["doc"]) if flow == "record" and a.get("doc") else None,
            doc_parts=tuple(str(x) for x in a.get("doc_parts") or ()) if flow == "record" else (),
            choice=a.get("choice") or None, like=a.get("like") or None, share=a.get("share") or None,
            words=tuple(str(x) for x in a.get("words") or ()),
            weak_words=tuple(str(x) for x in a.get("weak_words") or ()),
            side_words=tuple(str(x) for x in a.get("side_words") or ()),
            examples=tuple(str(x) for x in a.get("examples") or ()),
            setup=_page_setup(a["setup"]) if flow == "page_setup" and a.get("setup") else None,
        )
    except (KeyError, TypeError, ValueError):
        return None


@dataclass(frozen=True)
class ActionSet:
    items: dict[str, Action]
    source: str                      # seed | db
    # Onerilen (henuz acilmamis) islemler (061): yol listesine, model istemine ve "Ne yapalim?"a girmez;
    # yalniz isi zaten bu islemde olanlar (oneren kullanici) kullanir.
    proposed: dict[str, Action] = field(default_factory=dict)

    def ordered(self) -> list[Action]:
        return sorted(self.items.values(), key=lambda x: (x.order, x.key))


def build(rows: list[tuple[str, dict]], source: str) -> ActionSet:
    items = {}
    for key, a in rows:
        x = make(key, a or {})
        if x:
            items[key] = x
        else:
            log.warning("islem kaydi atlandi (bicim bozuk): %s", key)
    return ActionSet(items, source)


def load_seed(path: Path = SEED_PATH) -> ActionSet:
    data = json.loads(path.read_text(encoding="utf-8"))
    return build([(d["key"], {k: v for k, v in d.items() if k != "key"}) for d in data["actions"]], "seed")


_SEED = load_seed()
_current: ActionSet = _SEED
# Tohumdaki talep yollari: tip ipuclari ve calisma aninda sozluk okunamazsa son care.
SEED_ROUTES: tuple[str, ...] = tuple(x.key for x in _SEED.ordered() if x.route)


def current() -> ActionSet:
    return _current


def set_current(s: ActionSet | None) -> None:
    """Testler icin: None tohuma doner."""
    global _current
    _current = s or _SEED


def get(kind: str | None) -> Action | None:
    return _current.items.get(kind or "") or _current.proposed.get(kind or "")


def is_proposed(kind: str | None) -> bool:
    """Onerilmis ama herkese acilmamis islem (061)."""
    return bool(kind) and kind not in _current.items and kind in _current.proposed


def adopt(key: str, attrs: dict) -> Action | None:
    """Bu islemde onaylanan oneri bellege alinir (bir sonraki yenilemeye kadar; yenileme veritabanindan okur)."""
    x = make(key, attrs)
    if x is not None and key not in _current.items:
        _current.proposed[key] = x
    return x


def routes() -> tuple[str, ...]:
    """Etkin talep yollari (modelin secebilecegi is turleri), sozluk sirasiyla."""
    return tuple(x.key for x in _current.ordered() if x.route) or SEED_ROUTES


def flow(kind: str | None) -> str | None:
    x = get(kind)
    return x.flow if x else None


def is_local(kind: str | None) -> bool:
    x = get(kind)
    return bool(x and x.local)


def is_typed(kind: str | None) -> bool:
    x = get(kind)
    return bool(x and x.typed)


def is_listing(kind: str | None) -> bool:
    """Ilan akisi: satan/sunan kisi ilan yayinlar (plan ve eslesme bu akisa gore kurulur)."""
    return flow(kind) == "listing"


def is_plan(kind: str | None) -> bool:
    """Planlama akisi: teklif istenmez, ilan acilmaz; sorular islemin adimlarindan gelir."""
    return flow(kind) == "plan"


def is_record(kind: str | None) -> bool:
    """Belge akisi (061): bilgiler toplanir, onayla ozet belge hazirlanir ve is kapanir; karsi taraf yok."""
    return flow(kind) == "record"


def is_steps(kind: str | None) -> bool:
    """Adimli is (137): adimlar isin kendisinde durur (app/agent/steps.py)."""
    return flow(kind) == "steps"


def steps_kind() -> str | None:
    """Adimli akisi kullanan ilk etkin islem; yonetici kapattiysa None."""
    return next((x.key for x in _current.ordered() if x.flow == "steps"), None)


def solo(kind: str | None) -> bool:
    """Karsi tarafsiz akis (plan, belge, adimli is): teklif ve ilan adimi, eslesme gorunumu yok."""
    return flow(kind) in ("plan", "record", "steps")


def questions(kind: str | None) -> list[dict]:
    """Islemin kullaniciya sorulan adimlari: etiketi '?' ile bitenler ({"id", "label"}, sozluk sirasiyla).
    Model bu sorulari ayni id ile sorar; model yokken yedek kart bunlardan kurulur."""
    x = get(kind)
    return [{"id": str(s["id"]), "label": str(s["label"]), **{k: s[k] for k in ("measure", "short", "later") if s.get(k)}}
            for s in (x.steps if x else ()) if str(s.get("label") or "").rstrip().endswith("?") and s.get("id")]


def supply(kind: str | None) -> bool:
    """Satan / sunan taraf mi (sozlukteki `side`)."""
    x = get(kind)
    return bool(x and x.side == "supply")


def side_from(text: str | None) -> str | None:
    """Isin eyleminden ("satmak", "kiraya vermek") taraf: demand | supply; hicbir kok gecmiyorsa None. En uzun kok kazanir:
    "satın almak" alan taraftir. Kokler islemin kaydindan (100 kurulmamissa tohumdan)."""
    t = (text or "").lower()
    hits = [(len(w), x.side) for x in _current.ordered() for w in (x.side_words or getattr(_SEED.items.get(x.key), "side_words", ()))
            if w in t]
    return max(hits, key=lambda h: h[0])[1] if hits else None


def money_question(kind: str | None) -> dict | None:
    """Islemin tutar sorusu (measure = money); yoksa None. Tutari yalniz kullanici yazar."""
    return next((q for q in questions(kind) if q.get("measure") == "money"), None)


def paid_step(kind: str | None) -> dict | None:
    """Yayindan onceki ucretli adim (072): {"id", "label", "price": fiyat sozlugundeki kalem}. Ucret kodda degil, tutar da
    burada degil."""
    x = get(kind)
    return next((s for s in (x.steps if x else ()) if s.get("price") and not s.get("opens")), None)


def opening_step(kind: str | None) -> dict | None:
    """Yayini degil sayfadaki bir formu acan ucretli adim (082): `opens` = formu acilan moduller (or. randevu, kiralama)."""
    x = get(kind)
    return next((s for s in (x.steps if x else ()) if s.get("price") and s.get("opens")), None)


def priced_step(price_key: str | None) -> tuple[str, dict] | None:
    """Fiyat kaleminin kullanildigi ilk islem ve adimi."""
    return next(((x.key, s) for x in _current.ordered() for s in x.steps if price_key and s.get("price") == price_key), None)


def models() -> tuple[str, ...]:
    """Yeni kurulan islemin turlerini kullanabilecegi islemler (like): tur baglanan, kendisi baskasina benzemeyen yollar."""
    from app import catalog  # dongusel ice aktarmayi onler

    return tuple(x.key for x in _current.ordered() if x.route and x.typed and not x.like and not catalog.open_action(x.key))


def typed_routes() -> tuple[str, ...]:
    """Tur baglanan etkin islemler (sozluk sirasiyla)."""
    return tuple(x.key for x in _current.ordered() if x.typed)


def hold(kind: str | None) -> str | None:
    """Islemin yer ayirtma adiminin boyutu: slot (gun ve saat) | day_range (gun araligi) | ...; yoksa None. Veritabanindaki
    kayit bu adimi henuz tasimiyorsa tohumdan okunur."""
    for x in (get(kind), _SEED.items.get(kind or "")):
        if x and (d := next((s.get("dimension") for s in x.steps if s.get("primitive") == "hold"), None)):
            return str(d)
    return None


def after_steps(kind: str | None) -> tuple[dict, ...]:
    """Eslesmeden sonraki adimlar (035). Bos ise teklif secimi isi hemen kapatir (030)."""
    x = get(kind)
    return x.after if x else ()


def bid_spec(kind: str | None) -> dict | None:
    """Islemin sureli teklif toplama adimi (140): {best, start, days, extend, asked}; yoksa None."""
    x = get(kind)
    return next((s["bid"] for s in (x.steps if x else ()) if isinstance(s.get("bid"), dict)), None)


def bid_fees() -> set[str]:
    """Teklif verenden alinan ucretlerin fiyat kalemleri (`bid.fee`, 144)."""
    return {s["bid"]["fee"] for x in current().ordered() for s in x.steps if isinstance(s.get("bid"), dict) and s["bid"].get("fee")}


def close_outcome(kind: str | None) -> str | None:
    """Onayla kapanan akista (plan) yazilacak sonuc: islemin ilk sonucu (veride, kodda degil)."""
    x = get(kind)
    return x.outcomes[0] if x and x.outcomes else None


def counterpart(kind: str | None) -> str:
    x = get(kind)
    return (x.counterpart if x else None) or DEFAULT_COUNTERPART


def journey_key(kind: str | None) -> str | None:
    """Islemin metni yoksa akisinin varsayilan yol metni."""
    f = flow(kind)
    return FLOW_JOURNEY.get(f) if f else None


def outcomes_for(kind: str | None) -> set[str] | None:
    """Bu iste secilebilen sonuclar; None = sinir yok (sozlukte olmayan eski is)."""
    x = get(kind)
    return set(x.outcomes) if x and x.outcomes else None


def labels() -> dict[str, str]:
    return {x.key: x.label for x in _current.ordered()}


def starts() -> list[dict]:
    """Ana ekrandaki "Ne yapalim?" fiilleri: sohbetten acilan talep yollari, sozluk sirasiyla. Yeni bir islem
    sozluge eklenince burada kendiliginden gorunur (kodda islem adi yok)."""
    return [{"key": x.key, "label": x.label} for x in _current.ordered() if x.route]


def choices(first: str | None = None, *, limit: int = 16) -> list[dict]:
    """"Ne yapmak istiyorsun?" kartinin secenekleri: sohbetten acilan butun etkin islemler (sayfa kurmak dahil), sozluk
    sirasiyla. first: tahmin edilen islem, liste sinirina takilmasin diye her zaman listede kalir."""
    xs = [x for x in _current.ordered() if "chat" in x.entry and x.flow]
    keep = {x.key for x in xs if x.key == first or x.flow in ("page_setup", "steps")}
    room = limit - len(keep)
    out = []
    for x in xs:
        if x.key not in keep:
            if room <= 0:
                continue
            room -= 1
        out.append({"id": x.key, "label": x.choice or x.label})
    return out


def is_setup(kind: str | None) -> bool:
    """Sayfa kurma akisi: karti yoktur, kurulum formu acilir."""
    return flow(kind) == "page_setup"


def is_catalog(kind: str | None) -> bool:
    """Tedarikci katalogu (116): karti yoktur, kendi ekrani acilir."""
    return flow(kind) == "catalog"


def catalog_kind() -> str | None:
    """Tedarikci katalogu baglama islemi (116); kayit yoksa ya da kapaliysa None."""
    return next((x.key for x in _current.ordered() if x.flow == "catalog"), None)


def page_setup() -> PageSetup:
    """Sayfa kurulumunun etkin tanimi; kayitta yoksa (081 kurulmamis) tohumunki."""
    return next(x.setup for s in (_current, _SEED) for x in s.ordered() if x.setup)


@functools.cache
def page_setup_seed() -> dict:
    """Tohumdaki kurulumun ham hali (081'den once kurulmus kayit duzenlenirken eksik ayarlar buradan)."""
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    return next(a["setup"] for a in data["actions"] if a.get("setup"))


def examples(limit: int = 4) -> list[str]:
    """Ana ekrandaki ornek cumleler: her islemden sirayla birer tane, islemlerin kaydindan."""
    lists = [x.examples for x in _current.ordered() if x.route and x.examples] \
        or [x.examples for x in _SEED.ordered() if x.examples]
    turns = [xs[i] for i in range(max(map(len, lists), default=0)) for xs in lists if i < len(xs)]
    return list(dict.fromkeys(turns))[:limit]


def when_options(kind: str | None = None) -> list[dict]:
    """Karsi tarafa sorulan "Ne zaman?" secenekleri, en yakindan uzaga: islemin karsi taraf adimindan; yoksa ayni akistaki
    ilk islemden, o da yoksa tohumdan."""
    xs = [get(kind), *_current.ordered(), *_SEED.ordered()]
    return next([{"id": str(o["id"]), "label": str(o["label"])} for o in s["options"]]
                for x in xs if x for s in x.steps if s.get("options") and s.get("confirm") == "counterpart")


def _when() -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for x in (*_current.ordered(), *_SEED.ordered()):
        for s in x.steps:
            for i, o in enumerate(s.get("options") or ()):
                out.setdefault(str(o["id"]), (i, str(o["label"])))
    return out


def when_label(key: str | None) -> str | None:
    """Teklifte kayitli zaman anahtarinin gorunen adi (anahtar hicbir islemde yoksa None)."""
    return _when().get(key or "", (0, None))[1]


def when_rank(key: str | None) -> int:
    """Zaman seceneginin sirasi (0 en yakin); bilinmeyen en sona."""
    return _when().get(key or "", (9, ""))[0]


_VERB_END = re.compile(r"m[ae]k$")


def _stems(x: Action) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Islemin (guclu, zayif) kokleri. Kayitta yoksa (078 kurulmamis) tohumunki; tohumda da olmayan islemde
    adinin sozcukleri birlikte aranir ("Fatura kesmek" -> "fatura" ve "kes")."""
    for a in (x, _SEED.items.get(x.key)):
        if a is not None and (a.words or a.weak_words):
            return a.words, a.weak_words
    return (), ()


def guess(text: str) -> tuple[str, bool] | None:
    """Model yokken cumleden islem: (anahtar, kesin mi). Guclu kok zayifi, uzun kok kisayi yener; esitlikte sozluk
    sirasi. Kokler sozcuk basindan eslesir, harf farki (ı/i, ş/s) sayilmaz."""
    t = f" {fold(text)} "
    best: tuple[tuple[int, int], str] | None = None
    for x in _current.ordered():
        if "chat" not in x.entry or not x.flow:
            continue
        strong, weak = _stems(x)
        score = max([(2, len(w)) for w in map(fold, strong) if f" {w}" in t]
                    + [(1, len(w)) for w in map(fold, weak) if f" {w}" in t], default=None)
        if score is None and not strong and not weak:
            own = [_VERB_END.sub("", w) for w in fold(x.label).split() if len(w) > 2]
            if len(own) > 1 and all(f" {w}" in t for w in own):
                score = (2, sum(map(len, own)))
        if score is not None and (best is None or score > best[0]):
            best = (score, x.key)
    return (best[1], best[0][0] == 2) if best else None


def prompt_lines() -> str:
    """Modelin istemindeki talep yollari: '- get_service: usta, tamir ...' (sozluk sirasiyla)."""
    return "\n".join(f"- {x.key}: {' '.join(x.hint.split())}" for x in _current.ordered() if x.route and x.hint)


def digest() -> str:
    """Istemi etkileyen kisim (yollar + tanimlar) icin kisa iz; istem surumune eklenir."""
    return hashlib.sha256(prompt_lines().encode()).hexdigest()[:8]


SEED_DIGEST = digest()

# ---------------------------------------------------------------------------
# Veritabani
# ---------------------------------------------------------------------------
_SELECT = """SELECT name, attributes FROM core.nodes
              WHERE owner_id IS NULL AND kind = 'action' AND status = 'active'
              ORDER BY (attributes ->> 'order')::numeric NULLS LAST, name"""


async def refresh(conn: AsyncConnection) -> ActionSet:
    """Etkin islemleri yukler. Sozluk yoksa ya da hic etkin talep yolu yoksa tohum kalir."""
    global _current
    try:
        async with conn.transaction():
            cur = await conn.execute(_SELECT)
            rows = [(r["name"], r["attributes"]) if isinstance(r, dict) else (r[0], r[1]) for r in await cur.fetchall()]
    except (errors.UndefinedTable, errors.InsufficientPrivilege) as e:
        log.warning("islem sozlugu okunamadi, tohum kullaniliyor: %s", e)
        return _current
    s = build(rows, "db")
    s.proposed.update(await _proposals(conn))
    if not any(x.route for x in s.items.values()):
        if rows:
            log.warning("veritabaninda etkin talep yolu yok; tohum kullaniliyor")
        _current = _SEED
        return _current
    _current = s
    return _current


async def _proposals(conn: AsyncConnection) -> dict[str, Action]:
    """Onerilen islemlerin tanimi (061). Fonksiyon yoksa (061 kurulmamis) bos."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT name, attributes FROM core.action_proposals()")
            rows = [(r["name"], r["attributes"]) if isinstance(r, dict) else (r[0], r[1]) for r in await cur.fetchall()]
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return {}
    return {k: x for k, a in rows if (x := make(k, a or {}))}
