"""Cumleyle arama (Sozlesmeler 1.10): "sadece mavi renkli bmw 500000 e kadar" -> uyan yayindaki kayitlar, sirali.

Form, filtre ve kategori yok: kisi yazar, cekirdek olcutleri cumleden cikarir (wants.py) ve yayindaki kayitlarla tek tek
karsilastirir. Model cagrilmaz. Tur, marka ya da islem adi burada yazmaz: hangi ozelligin arandigi turun alanlarindan
(katalog) ve kayitlarda yazandan anlasilir; ilan, talep ve isletme sayfasindaki kalem ayni yoldan gecer.

- Uyan: cumledeki her olcut kayitta yaziyor. Tutar verildiyse ucuzdan pahaliya, yoksa yeniden eskiye.
- Yakin: tek olcutu tutmuyor ya da yazmiyor; nedeni yazilir ("Fiyat: 520.000 TL", "Renk yazmıyor"). Uyan gibi gosterilmez.
- Baska marka, baska tur, satilik yerine kiralik: hic gosterilmez.
- Siralama odemeden etkilenmez; listede sponsorlu yer yoktur.
Uygun kayit yoksa None doner ve cumle bugunku gibi is olur: satan ya da sunan kisi talebi gorur.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from psycopg import AsyncConnection, errors

from app import actions, catalog, directory, limits
from app.agent.wants import (
    YEARS,
    Bound,
    Want,
    Word,
    acts,
    book,
    interval,
    parse,
    same,
    tokens,
    unit_key,
)
from app.places.tr import fold

log = logging.getLogger("n3.find")

POOL = 600              # karsilastirilan en cok aday (yere, tutara ve istenen siraya en uygunlar)
WIDE_POOL = 2000        # veritabaninin siralayamadigi olcut varsa (kilometre, "dizel olmasın"): daha cok aday burada karsilastirilir
NEAR_POOL = 200         # yakinlar icin ek aday
MAX_ITEMS, MAX_NEAR, PER_PAGE = 30, 6, 3
FAR = 0.3               # sinirin bu kadar otesi "yakin" degildir (450 bin istenirken 900 bin gosterilmez)
FAR_YEARS = 3
FACTS = 4


# ---------------------------------------------------------------------------
# Kayit
# ---------------------------------------------------------------------------
@dataclass
class Record:
    id: str
    name: str
    type: str | None
    fields: list[tuple[str, str]]
    price: tuple[float, float] | None = None
    price_text: str | None = None
    area: dict = field(default_factory=dict)
    side: str = "supply"
    rent: bool = False
    text: str = ""
    page: str | None = None      # kalemin bulundugu isletme sayfasi
    photo: str | None = None
    own: bool = False
    at: datetime | None = None
    goods: bool = False          # stokla satilan urun: ne oldugunu adi ve bilgisi soyler, turu degil

    def __post_init__(self) -> None:
        self.head = tokens(self.name)
        self.vals = [(fold(k), tokens(v)) for k, v in self.fields]
        self.body = tokens(self.text)
        self.kin = _type_words(self.type)


def _type_words(key: str | None) -> list[str]:
    out: set[str] = set()
    for k in catalog.path(key):
        if t := catalog.get(k):
            out.update(x for w in (t.label, t.search_label, *t.item_words, *t.words) for x in tokens(w))
    return sorted(out)


def _type_heads(key: str) -> tuple[set[str], set[str]]:
    """Turu adlandiran sozcukler, tamlamada sonuncusu: "Cep telefonu" telefondur, "Telefon aksesuarı" aksesuardir.
    (tek basina adlandiran, birden cok seyi toplayan adin parcasi: "Çanta ve cüzdan")."""
    one, part = set(), set()
    t = catalog.get(key)
    for w in (t.label, t.search_label, *t.item_words) if t else ():
        xs = [p[-1] for x in re.split(r" ve |[,/]", w or "") if (p := tokens(x))]
        (one if len(xs) == 1 else part).update(xs)
    return one, part - one


def _calls_type(key: str, alt: str) -> bool:
    """Bu ad turun kendisini mi soyluyor. Yalniz turun adina bakilir: altinda sayilan urun adlari ("tişört") turun parcasidir."""
    t = catalog.get(key)
    return any(_in(tokens(x), alt) or fold(x) == alt for x in (t.label, t.search_label) if x) if t else False


def _rents(text: str) -> bool:
    """Metin gun araligiyla kullanilan bir islemi mi soyluyor ("Kiralık daire"): islemin yer ayirtma adimindan (sozluk)."""
    g = actions.guess(text)
    return bool(g and g[1] and actions.hold(g[0]) == "day_range")


def _money(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".") + " TL"


def records(row: dict, me: UUID | None = None) -> list[Record]:
    """Yayindaki kayit -> karsilastirilacak kalemler: ilan ve talep tektir, isletme sayfasinda her sunulan ayri."""
    from app.agent.booking import KIND, public_business

    a = limits.without_prices(row["attributes"] or {})      # fiyatin kapali oldugu meslek (107)
    base = {"goods": _in_stock(row), "id": str(row["id"]), "own": me is not None and row["owner_id"] == me, "at": row["created_at"]}
    if a.get("kind") != KIND:
        fields = [(str(f.get("label") or ""), str(f.get("value") or "")) for f in a.get("fields") or []]
        i = _price_at(a, fields)
        price = interval(fields[i][1]) if i is not None else None
        amount = ((a.get("product") or {}).get("price") or {}).get("amount")
        return [Record(name=row["name"], type=a.get("type"), fields=[f for k, f in enumerate(fields) if k != i],
                       price=(amount, amount) if amount else price[:2] if price else None,
                       price_text=fields[i][1] if i is not None else None, area=a.get("area") or {}, side=a.get("side") or "supply",
                       rent=_rents(f"{row['name']} {a.get('action') or ''}"), text=f"{a.get('object') or ''} {a.get('text') or ''}",
                       photo=(a.get("photos") or [None])[0], **base)]
    out = []
    for o in (public_business(a) or {}).get("offerings") or []:
        if o.get("stock") == 0:
            continue
        ps = [y["price_try"] for y in (o.get("variants") or [o]) if y.get("price_try") is not None] or \
            ([o["price_try"]] if o.get("price_try") is not None else [])
        fields = [(str(x.get("label") or ""), " ".join(filter(None, (", ".join(x["v"]) if isinstance(x.get("v"), list) else str(x.get("v") or ""), x.get("unit")))))
                  for x in o.get("specs") or []]
        if vs := [str(v.get("name")) for v in o.get("variants") or [] if v.get("name")]:
            fields.append(("Seçenekler", ", ".join(vs)))
        out.append(Record(name=str(o.get("name") or row["name"]), type=o.get("kind") or a.get("type") or a.get("trade"), fields=fields,
                          price=(min(ps), max(ps)) if ps else None,
                          price_text=(_money(min(ps)) + (" ve üzeri" if max(ps) > min(ps) else "") + (f" / {o['unit']}" if o.get("unit") else "")) if ps else None,
                          area=a.get("place") or {}, rent=bool(o.get("rent_units")), page=row["name"],
                          text=" ".join(str(x) for x in (row["name"], a.get("type_label")) if x), photo=o.get("photo"), **base))
    return out


def _price_at(a: dict, fields: list[tuple[str, str]]) -> int | None:
    """Tutarin yazdigi alan: islemin tutar sorusu, yoksa turun kendi alani olmayan ilk TL'li deger."""
    q = actions.money_question(a.get("kind")) or {}
    asked = {fold(q.get(k)) for k in ("short", "label") if q.get(k)}
    own = {fold(f.label) for f in catalog.listing_fields(a.get("type"))}
    return next((i for i, (k, _) in enumerate(fields) if fold(k) in asked), None) if asked and any(fold(k) in asked for k, _ in fields) else \
        next((i for i, (k, v) in enumerate(fields) if fold(k) not in own and (n := interval(v)) and n[2] == "money"), None)


# ---------------------------------------------------------------------------
# Karsilastirma
# ---------------------------------------------------------------------------
@dataclass
class Fit:
    rec: Record
    why: list[str] = field(default_factory=list)      # tutmayan olcutler (kisiye yazilir)
    out: bool = False                                 # baska bir sey: hic gosterilmez
    used: list[str] = field(default_factory=list)     # tutan ozellikler (alan adi), satirda once bunlar yazar


def _in(toks: list[str], alt: str) -> str | None:
    """Alt sozcuk ya da soz obegi bu parcalarda geciyorsa kayittaki yazilisi."""
    p = alt.split()
    if len(alt) <= 2:                                             # "iç", "için" ya da "içinde" degildir
        return alt if alt in toks else None
    if len(p) == 1:
        return alt if alt in toks else next((t for t in toks if same(alt, t) and not _another(alt, t)), None)
    return alt if any(toks[i:i + len(p)] == p for i in range(len(toks))) else None


def _another(alt: str, t: str) -> bool:
    """"takımı", takının "-m" iyeligi degildir: takım baska bir addir. Kayitta kimse "takım benim" demez."""
    return len(t) > len(alt) and alt[-1] in "aeiou" and t[len(alt)] == "m"


def _about(label: str, name: str) -> bool:
    return any(same(label, t) for t in name.split())


def _option_labels() -> dict[str, set[str]]:
    """Katalogdaki secenek -> alan adlari: "dizel" -> {"yakit"}, "mavi" -> {"renk"}."""
    out: dict[str, set[str]] = {}
    yn = {p[0] for p in (*book()["yes"], *book()["no"])}
    for t in catalog.current().types.values():
        for f in (*t.fields, *t.listing.get("fields", ())):
            for o in f.options:
                toks = tokens(o)
                for k in {" ".join(toks), *(x for x in toks if len(x) > 2 and not x.isdigit())} - yn:
                    out.setdefault(k, set()).add(fold(f.label))
    return out


def _identity(type_key: str | None) -> set[str]:
    """Seyin ne oldugunu soyleyen alanlar (marka gibi): tutmazsa kayit "yakin" da sayilmaz. Ilan yuzunun ad alanlari
    (catalog.listing_for), yoksa turun serbest yazilan ilk alani."""
    fs = catalog.listing_fields(type_key)
    ids = catalog.listing_for(type_key).get("name") or tuple(f.id for f in fs[:1] if f.type == "text")
    return {fold(f.label) for f in fs if f.id in ids}


class Matcher:
    """Bir istek ile aday kayitlar. Hangi sozcugun hangi ozellik oldugu butun adaylara bakilarak bir kez bulunur."""

    def __init__(self, want: Want, recs: Iterable[Record], drop: set[str] = frozenset()):
        self.recs = [r for r in recs if r.side == want.side]
        self.said = want                                          # cumlenin tamami (kayitta yazmayan "M" da secenek olabilir)
        self.opts = _option_labels()
        self.rent = _rents(want.text)
        verbs = {w for a in actions.current().ordered() if actions.hold(a.key) == "day_range" for w in map(fold, a.words)} if self.rent else set()
        want = replace(want, words=tuple(w for w in want.words if not any(x.startswith(v) for x in w.alts for v in verbs)))
        self.kinds = {w.key for w in want.words if self._is_type(w)}
        self.heads = {w.key for w in want.words if any(_in(r.head, a) for r in self.recs for a in w.alts)}
        # "tıraş olacağım": fiil aranan seyin olcutu degildir, bir kaydin aciklamasinda gecse de
        self.acts = {w.key for w in want.words if self._is_act(w)}
        want = want.without(self.acts)
        self.labels = {w.key: self._label_of(w) for w in want.words}
        seen = {w.key for w in want.words if w.label or self.labels[w.key] or w.key in self.kinds | self.heads
                or any(_in(r.body, a) for r in self.recs for a in w.alts)}
        self.unknown = [w for w in want.words if w.key not in seen]
        words = [w for w in want.words if w.key in seen]
        # Kisi ayni ozelligi sonradan yeniden soylediyse sonuncusu gecerli: "mavi ..." sonra "siyah olsun"
        last = {self.labels[w.key]: w.part for w in words if self.labels[w.key] and not w.neg}
        # (o sonuncusu cikarilirsa oncekine donulmez: renk artik aranmiyor)
        self.want = replace(want, words=tuple(w for w in words if w.neg or not self.labels[w.key] or w.part == last[self.labels[w.key]])).without(drop)
        self.unknown = [w for w in self.unknown if w.key not in drop]
        # Aranan seyin kendisi (adin sonuncusu) ve onu adlandiran turler: "telefon" arayana "Telefon kılıfı" gosterilmez
        self.topic = next((w for w in reversed(self.want.words) if not w.neg and self._names(w) and not all(a.isdigit() for a in w.alts)), None)
        named = {k: _type_heads(k) for k in catalog.current().types} if self.topic else {}
        hits = [{k for k, h in named.items() if any(_in(sorted(h[i]), a) for a in self.topic.alts)} for i in (0, 1)]
        if self.topic is not None and self.topic.types:
            hits[0] = set(self.topic.types)
        self.exact = bool(hits[0])
        self.topic_types = hits[0] or hits[1]
        # "tişört" Giyim turunun adi degil, icindeki seylerden biridir: Giyim'deki her urun tişört sayilmaz (Tişört turu acilsa da)
        self.called = {k for k in self.topic_types if self.topic.types or any(_calls_type(k, a) for a in self.topic.alts)}
        self.inside = bool(self.topic_types - self.called)
        self.qualified = any(w is not self.topic and not w.neg and not self.labels[w.key] and not all(a.isdigit() for a in w.alts) for w in self.want.words)
        # "Çanta ve cüzdan": cuzdan arayana, adinda cuzdan yazan kayit varken canta gosterilmez
        self.told = any(self._tells(r) for r in self.recs if self.topic_types & set(catalog.path(r.type)))

    def _tells(self, r: Record) -> bool:
        return self.topic is not None and any(_in(x, a) for x in (r.head, r.body, *(v for _, v in r.vals)) for a in self.topic.alts)

    @staticmethod
    def _tells_all(r: Record, w: Word) -> bool:
        return any(_in(x, a) for x in (r.head, r.body, *(v for _, v in r.vals)) for a in w.alts)

    def _other(self, r: Record) -> bool:
        """Kayit aranan sey degil mi: turu baska ve onu yalniz niteleyici olarak aniyor ("Telefon kılıfı")."""
        if not self.topic_types or not catalog.get(r.type):
            return False
        if self.topic_types & set(catalog.path(r.type)):
            if r.goods and not self.called & set(catalog.path(r.type)):
                return not any(_in(x, a) for x in (r.head, *(v for _, v in r.vals)) for a in self.topic.alts)
            return not self.exact and self.told and not self._tells(r)
        if any(r.type in catalog.path(k) for k in self.topic_types):                 # ust tur: kayit kendisi soylemeli
            return not self._tells(r)
        if self.exact and not self.qualified:                                       # "araba" oyuncak araba degildir, "oyuncak araba" odur
            return True
        name = list(r.head)
        while len(name) > 1 and (name[-1].isdigit() or name[-1] in self.opts):      # sondaki renk, beden
            name.pop()
        return not any(t != a and same(a, t) or t == a and i == len(name) - 1 for a in self.topic.alts for i, t in enumerate(name))

    @staticmethod
    def _is_type(w: Word) -> bool:
        return bool(w.types) or any(_in(_type_words(t.key), a) for t in catalog.current().types.values() for a in w.alts if not a.isdigit())

    def _is_act(self, w: Word) -> bool:
        kind = None if w.types or w.named else acts(w.alts[-1])
        return kind == "does" or kind == "may_do" and w.key not in self.kinds | self.heads and w.alts[-1] not in self.opts

    def _label_of(self, w: Word) -> str | None:
        got: Counter[str] = Counter()
        for r in self.recs:
            got.update(k for k, v in r.vals if any(_in(v, a) for a in w.alts))
        if got:
            return max(got, key=lambda k: (bool(w.label) and _about(w.label, k), got[k]))
        ls = {x for a in w.alts for k, names in self.opts.items() if same(k, a) for x in names}
        have = Counter(k for r in self.recs for k, _ in r.vals if k in ls)
        return have.most_common(1)[0][0] if have else next(iter(sorted(ls)), None)

    def subject(self) -> bool:
        """Cumlede aranan seyin kendisi var mi (tur, marka, kaydin adi); yalniz "mavi" ya da "500 bin" bir sey soylemez."""
        return any(self._names(w) for w in self.want.words if not w.neg)

    def _names(self, w: Word) -> bool:
        label = self.labels[w.key]
        if w.key in self.kinds or label and any(label in _identity(r.type) for r in self.recs):
            return True
        return w.key in self.heads and not label                  # "Mavi araba" adli kayit, maviyi aranan sey yapmaz

    def fits(self) -> list[Fit]:
        limit = 2 if len(self.want.words) + len(self.want.bounds) >= 4 else 1
        out = [self.fit(r) for r in self.recs]
        return [f for f in out if not f.out and len(f.why) <= limit]

    def fit(self, r: Record) -> Fit:
        f = Fit(r)
        if self.rent != r.rent:
            if self.rent:
                f.out = True
            else:
                f.why.append("Kiralık")
        for w in self.want.words:
            self._word(f, w)
        for b in self.want.bounds:
            self._bound(f, b)
        self._place(f)
        return f

    def _word(self, f: Fit, w: Word) -> None:
        r, label = f.rec, self.labels[w.key]
        shown = {fold(k): (k, v) for k, v in r.fields}
        if w.label and w.alts == (w.label,):                      # "eşyalı": evet-hayir alani
            k = next((k for k, _ in r.vals if _about(w.label, k)), None)
            v = dict(r.vals).get(k) or []
            yes = any(p[0] in v for p in book()["yes"])
            no = any(p[0] in v for p in book()["no"])
            if yes and not w.neg or no and w.neg:
                f.used.append(k)
            elif yes or no:
                f.why.append(f"{shown[k][0]}: {shown[k][1]}")
            else:
                f.why.append(f"{_label_name(r.type, w.label)} yazmıyor")
            return
        if w.types and not w.neg:                                 # turun adi butun olarak soylendi: turu o olan ya da adinda oyle yazan
            if w.types & set(catalog.path(r.type)) or self._tells_all(r, w):
                return
            if r.type and any(r.type in catalog.path(k) for k in w.types):      # turu daha genel yazilmis kayit: belki odur
                f.why.append(f"“{_shown(self, w)}” yazmıyor")
            else:
                f.out = True
            return
        if w.named:
            f.out = f.out or not any(_in(r.head, a) for a in w.alts)
            return
        if w is self.topic and self._other(r):
            f.out = True
            return
        hit = next((k for k, v in r.vals if any(_in(v, a) for a in w.alts) and (not w.label or _about(w.label, k) or label != k)), None)
        if w.neg:
            f.out = f.out or hit is not None or any(_in(r.head, a) for a in w.alts)
            return
        if hit is not None:
            f.used.append(hit)
            return
        if label in shown and w.key not in self.kinds:            # ozelligi yaziyor ama baska
            f.out = f.out or label in _identity(r.type)
            f.why.append(f"{shown[label][0]}: {shown[label][1]}")
            return
        if any(_in(x, a) for x in (r.head, r.body, r.kin) for a in w.alts):
            return
        if self._names(w):
            f.out = True
        elif label:
            f.why.append(f"{_label_name(r.type, label)} yazmıyor")
        else:
            f.why.append(f"“{w.alts[0]}” yazmıyor")

    def _bound(self, f: Fit, b: Bound) -> None:
        r = f.rec
        name, val, shown, year = self._measure(r, b)
        if name is None:
            if b.word:                                            # yil alani olmayan turde "2012": kayitta gecmeli
                if not any(_in(x, b.word) for x in (r.head, r.body, *(v for _, v in r.vals))):
                    f.out = True
            else:
                f.out = True                                      # bu turde boyle bir olcu yok (evde kilometre)
            return
        if val is None:
            f.why.append(f"{name} yazmıyor")
            return
        lo, hi = b.lo if b.lo is not None else float("-inf"), b.hi if b.hi is not None else float("inf")
        if val[0] <= hi and val[1] >= lo:
            f.used.append(fold(name))
            return
        gap = val[0] - hi if val[0] > hi else lo - val[1]
        if gap > (FAR_YEARS if year else FAR * abs(hi if val[0] > hi else lo)):
            f.out = True
        f.why.append(f"Fiyat sınırın {'üstünde' if val[0] > hi else 'altında'}" if name == "Fiyat" else f"{name}: {shown}")

    def _measure(self, r: Record, b: Bound) -> tuple[str | None, tuple[float, float] | None, str | None, bool]:
        """Sinirin bu kayittaki karsiligi: (alanin adi, deger, gorunen yazi, yil mi)."""
        if b.unit == "money":
            return "Fiyat", r.price, r.price_text, False
        years = b.unit is None and all(v in YEARS for v in (b.lo, b.hi) if v is not None)
        defs = [d for d in catalog.listing_fields(r.type) if d.type == "number"]

        def about(label: str, unit: str | None) -> bool:
            if b.unit:
                return unit == b.unit or any(unit_key(t) == b.unit for t in label.split())
            return _about(b.hint, label) if b.hint else unit is None and any(same(p[0], t) for p in book()["year"] for t in label.split())

        for k, v in r.fields:
            n = interval(v)
            if n and n[2] != "money" and about(fold(k), n[2] or next((unit_key(d.unit) for d in defs if d.unit and fold(d.label) == fold(k)), None)):
                return k, n[:2], v, years
        d = next((d for d in defs if about(fold(d.label), unit_key(d.unit))), None)
        if d:
            return d.label, None, None, years
        return ("Fiyat", r.price, r.price_text, False) if years and b.word is None and not b.hint else (None, None, None, False)

    def _place(self, f: Fit) -> None:
        p, a = self.want.place, f.rec.area
        if not p:
            return
        if not a.get("city"):
            f.why.append("Yeri yazmıyor")
        elif a["city"] != p["city"] or p.get("district") and a.get("district") and a["district"] != p["district"]:
            f.why.append(_where(a))


def _label_name(type_key: str | None, label: str) -> str:
    """Alanin gorunen adi: once turun kendisinden, sonra katalogun tamamindan."""
    pool = [*catalog.listing_fields(type_key), *(f for t in catalog.current().types.values() for f in (*t.fields, *t.listing.get("fields", ())))]
    return next((f.label for f in pool if fold(f.label) == label or label in fold(f.label).split()), label.capitalize())


def _where(a: dict) -> str:
    return " / ".join(x for x in (a.get("district"), a.get("city")) if x)


# ---------------------------------------------------------------------------
# Siralama ve gorunum
# ---------------------------------------------------------------------------
def _way(want: Want) -> tuple[str, str | None]:
    """Listenin sirasi: ("asc" | "desc" | "new", None = tutar | alanin adi)."""
    return want.sort or (("asc", None) if any(b.unit == "money" for b in want.bounds) else ("new", None))


def _sorted(fits: list[Fit], want: Want) -> tuple[list[Fit], str]:
    way, by = _way(want)
    if way == "new":
        def val(f: Fit):
            return -(f.rec.at.timestamp() if f.rec.at else 0)
        name = "yeniden eskiye"
    else:
        found: list[str] = []

        def val(f: Fit):
            if by is None:
                n = f.rec.price
            else:
                k, n = next(((k, n) for k, v in f.rec.fields if (n := interval(v)) and (n[2] == by or _about(by, fold(k)))), (None, None))
                found.extend([k] if k else [])
            return (n is None, 0 if n is None else n[0] if way == "asc" else -n[1])
        name = ""
    out = sorted(fits, key=lambda f: (len(f.why), sum("yazmıyor" not in x for x in f.why), val(f), f.rec.id))
    if way != "new":
        name = ("ucuzdan pahalıya" if way == "asc" else "pahalıdan ucuza") if by is None else \
            f"{found[0].lower() if found else by} {'düşükten yükseğe' if way == 'asc' else 'yüksekten düşüğe'}"
    return out, name


def _item(f: Fit) -> dict:
    r = f.rec
    first = {k for k in _identity(r.type)}
    ids = [v for k, v in r.fields if fold(k) in first and fold(v) not in fold(r.name)]
    if ids and len(r.fields) > len(ids):                          # "BMW 320i": adi "Satılık araba" olan kayitlar ayirt edilsin
        model = next((v for k, v in r.fields if fold(k) == "model" and fold(k) not in first), None)
        ids += [model] if model else []
    left = [(k, v) for k, v in r.fields if v not in ids]
    left = [x for x in left if fold(x[0]) in f.used] + [x for x in left if fold(x[0]) not in f.used]
    yn = {p[0] for p in (*book()["yes"], *book()["no"])}
    facts = [f"{k}: {v}" if fold(v) in yn else v for k, v in left[:FACTS]]
    title = " ".join(ids)
    return {"listing_id": r.id, "title": (title or r.name)[:120], **({"sub": r.name[:80]} if title else {}), **({"page": r.page[:80]} if r.page else {}),
            **({"price": r.price_text[:60]} if r.price_text else {}), "facts": [x[:60] for x in facts],
            **({"where": w} if (w := _where(r.area)) else {}), **({"photo": r.photo} if r.photo else {}), **({"own": True} if r.own else {}),
            **({"why": [x[:80] for x in f.why]} if f.why else {})}


def _shown(m: Matcher, w: Word) -> str:
    """Olcutun yazilisi: kayittaki ya da katalogdaki bicimi ("bmw" -> "BMW", "dizel" -> "Dizel")."""
    names = []
    for a in w.alts:
        n = len(a.split())
        texts = [v for r in m.recs for k, v in r.fields if fold(k) == m.labels[w.key]] + \
                [o for t in catalog.current().types.values() for f in t.fields if fold(f.label) == m.labels[w.key] for o in f.options] + \
                [r.name for r in m.recs]
        got = next((" ".join(ws[i:i + n]) for t in texts for ws in [t.replace(",", " ").split()] for i in range(len(ws))
                    if tokens(" ".join(ws[i:i + n])) == a.split()), None)
        got = got or next((" ".join(ws[i:i + n]) for ws in [m.want.text.replace(",", " ").replace(";", " ").split()] for i in range(len(ws))
                           if " ".join(tokens(" ".join(ws[i:i + n]))) == a), a)
        names.append(({"i": "İ", "ı": "I"}.get(got[0]) or got[0].upper()) + got[1:])
    return " veya ".join(names) + (" olmasın" if w.neg else "")


def _num(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".") if v >= 10000 else f"{v:g}".replace(".", ",")


def _limit(m: Matcher, b: Bound) -> dict:
    name = next((n for r in m.recs if (n := m._measure(r, b)[0])), None) or "Sayı"
    unit = "TL" if name == "Fiyat" else next((u for u in {"m2": "m²", "yil": "yıl", "kisi": "kişi"}.items() if u[0] == b.unit), (None, b.unit or ""))[1]
    n = lambda v: f"{_num(v)} {unit}".strip()   # noqa: E731
    if b.lo is None:
        text = f"en çok {n(b.hi)}"
    elif b.hi is None:
        text = f"en az {n(b.lo)}"
    elif b.lo == b.hi:
        text = n(b.lo)
    else:
        text = f"{_num(b.lo)} - {n(b.hi)}"
    return {"key": b.key, "label": name, "value": text}


def _chips(m: Matcher) -> list[dict]:
    w = m.want
    out = []
    for x in w.words:
        if x.label and x.alts == (x.label,):
            out.append({"key": x.key, "label": _label_name(None, x.label), "value": "Hayır" if x.neg else "Evet"})
            continue
        lab = m.labels[x.key] if x.key not in m.kinds else None
        out.append({"key": x.key, **({"label": _label_name(next((r.type for r in m.recs), None), lab)} if lab else {}), "value": _shown(m, x)})
    subject = [x.key for x in w.words if not x.neg and m._names(x)]
    if len(subject) == 1:                                         # aranan seyin kendisi cikarilamaz: geriye arama kalmaz
        next(c for c in out if c["key"] == subject[0])["fixed"] = True
    out += [_limit(m, b) for b in w.bounds]
    if w.place:
        out.append({"key": "place", "label": "Yer", "value": _where(w.place)})
    return [{k: v if v is True else str(v)[:60] for k, v in c.items()} for c in out]


def _sentence(m: Matcher, chips: list[dict]) -> str:
    """Listeden baslayan isin ilk cumlesi: ekranda duran olcutler, baska bir sey degil. Virgulsuz ve noktasiz tek cumle:
    cok isli mesaj gibi bolunmez (split.py)."""
    parts = []
    for c in chips:
        label, v = c.get("label"), c["value"]
        if label and v in ("Evet", "Hayır"):
            v = label + (" olmasın" if v == "Hayır" else "")
        elif c["key"][0] == "b" and label != "Fiyat":
            v = f"{label} {v}"
        parts.append(re.sub(r"(?<=\d)\.(?=\d{3})", "", v).replace(" / ", " "))
    return (" ".join(parts) + (" kiralık arıyorum" if m.rent else " arıyorum"))[:300]


# ---------------------------------------------------------------------------
# Arama
# ---------------------------------------------------------------------------
_SELECT = """SELECT id, owner_id, name, attributes, created_at FROM core.nodes n
              WHERE kind = 'listing' AND visibility = 'public' AND status = 'active' AND NOT attributes ? 'unlisted'
                AND (attributes ->> 'expires_at')::timestamptz > now()"""


def _lexemes(alt: str) -> list[str]:
    """Dizinde aranacak bicimler: sozcugun kendisi (devamiyla) ve ekleri atilmis hali ("bmwler" -> "bmw")."""
    out = []
    for w in alt.split():
        if w.isalnum() and len(w) <= 2:
            out.append(w)                                         # "ic:*" "için" gecen her kaydi getirirdi
        elif w.isalnum():
            out += [f"{w}:*", *(w[:k] for k in range(3, len(w)) if same(w[:k], w))]
    return list(dict.fromkeys(out))


def _type_mark(key: str) -> str:
    """Kaydin turu dizinde bu sozcukle durur (106)."""
    return "tyq" + "".join(c for c in key if c.isalnum())


def pool_size(want: Want) -> int:
    hard = _way(want)[1] or any(b.unit != "money" for b in want.bounds) or any(w.neg for w in want.words)
    return WIDE_POOL if hard else POOL


async def _pool(conn: AsyncConnection, want: Want) -> list[dict]:
    """Aday kayitlar: once cumledeki her sozcugun gectigi kayitlar, sonra biri eksik olanlar (yakinlar)."""
    groups, wider = [], []
    for w in want.words:
        if w.neg:
            continue
        if w.types:                                               # butun olarak yazan ya da turu o olan; turu daha genel yazilanlar "yakin"
            kin = [k for k in catalog.current().types if w.types & set(catalog.path(k))]
            groups.append("(" + " | ".join(["(" + " <-> ".join([*a.split()[:-1], a.split()[-1] + ":*"]) + ")" for a in w.alts] + [_type_mark(k) for k in kin]) + ")")
            ups = {k for x in w.types for k in catalog.path(x)[1:]} - w.types
            wider.append((len(groups) - 1, "(" + " | ".join(_type_mark(k) for k in sorted(ups)) + ")"))
            continue
        if w.named:                                               # adinda gecmeli: biri eksik adaylarda da bu sozcuk aranir
            wider.append((len(groups), "()"))
            groups.append("(" + " | ".join("(" + " & ".join("(" + " | ".join(_lexemes(x) or [x]) + ")" for x in a.split() if any(map(str.isalnum, x))) + ")" for a in w.alts) + ")")
            continue
        g = [x for a in w.alts for x in _lexemes(a)]
        g += [_type_mark(k) for k in catalog.current().types if any(_in(_type_words(k), a) for a in w.alts if not a.isdigit())]
        if g:
            groups.append("(" + " | ".join(dict.fromkeys(g)) + ")")
    if not groups:
        return []
    every = " & ".join(groups)
    less = ["(" + " & ".join(groups[:i] + groups[i + 1:]) + ")" for i in range(len(groups)) if len(groups) > 1 and i not in dict(wider)]
    less += ["(" + " & ".join(groups[:i] + [up] + groups[i + 1:]) + ")" for i, up in wider if up != "()"]
    but_one = " | ".join(less) or None
    place, size = want.place or {}, pool_size(want)
    money = [b for b in want.bounds if b.unit == "money"]
    way, by = _way(want)
    args = {"side": want.side, "city": place.get("city"), "district": place.get("district"), "way": "new" if by else way,
            "lo": max((b.lo for b in money if b.lo is not None), default=None), "hi": min((b.hi for b in money if b.hi is not None), default=None)}
    # Dizin satir guvenligi altinda kullanilamaz: adaylarin kimligini islev bulur, kayit yine guvenlikle okunur. 123 yeri,
    # tutari ve sirayi butun kayitlara uygular; 119 yalniz en yenileri verir
    head = "SELECT n.id, n.owner_id, n.name, n.attributes, n.created_at FROM "
    tail = " WITH ORDINALITY AS f(id, nth) JOIN core.nodes n ON n.id = f.id ORDER BY f.nth"
    best = f"{head}core.listing_find(%(q)s::tsquery, %(side)s, %(city)s, %(district)s, %(lo)s::numeric, %(hi)s::numeric, %(way)s, %(n)s){tail}"
    found = f"{head}core.listing_find(%(q)s::tsquery, %(city)s, %(n)s){tail}"
    slow = _SELECT + """ AND core.listing_words(name, attributes) @@ %(q)s::tsquery
        ORDER BY (coalesce(attributes #>> '{area,city}', attributes #>> '{place,city}') = %(city)s) DESC NULLS LAST, created_at DESC LIMIT %(n)s"""
    for sql in (best, found, slow):                                    # found: 123, slow: 119 calistirilmadi
        try:
            async with conn.transaction():
                rows = await (await conn.execute(sql, {**args, "q": every, "n": size})).fetchall()
                if but_one and len(rows) < size:
                    have = {r["id"] for r in rows}
                    rows += [r for r in await (await conn.execute(sql, {**args, "q": but_one, "n": NEAR_POOL + len(rows)})).fetchall() if r["id"] not in have]
                return rows
        except (errors.UndefinedFunction, errors.InsufficientPrivilege):
            continue
    return await (await conn.execute(_SELECT + " ORDER BY created_at DESC LIMIT %s", (POOL,))).fetchall()      # 106 da yok: en yeni kayitlar


def _place(text: str) -> dict | None:
    from app.places import areas as tr_areas
    from app.places.search import resolve_place

    known = [{"city": c, "district": d, "n": 1} for c in tr_areas.cities() for d in tr_areas.districts(c)]
    p = resolve_place(text, known) if known else None
    return {"city": p["city"], **({"district": p["district"]} if p.get("district") else {})} if p else None


def _asks_list(text: str, want: Want) -> bool:
    """Cumle bir liste istegi mi: arayan taraf ve somut bir olcut. Satan, plan yapan ya da sayfa kuran degil; yerinde
    yapilan iste (usta, randevu) yalniz tutar siniri ya da acik liste sozcugu varsa."""
    rest = " ".join(w for w in fold(text).split() if (w,) not in book()["sale"])
    g = actions.guess(rest)
    a = actions.get(g[0]) if g else None
    if want.side == "demand":
        return True                                               # "mavi araba arayanlar": talepler
    if a is not None and (a.side == "supply" or a.flow != "quote" or a.local and not (want.cue or want.directed and any(b.unit == "money" for b in want.bounds))):
        return False
    if want.sale and not (want.directed or want.cue or a is not None):
        return False                                              # "Satılık mavi bmw 485000 TL": satanin cumlesi de olabilir
    if directory.said(text) and not want.bounds and not want.cue:
        return False                                              # platformun kendi cumlesi (dugme, giris sayfasi) is baslatir
    return bool(want.bounds or want.cue or want.place or len(want.words) > 1)


def _asks_goods(text: str, want: Want) -> bool:
    """Bir sey ariyor ama olcut soylemedi: "telefon kılıfı almak istiyorum" ya da yalniz "iç giyim". Satista stoklu urun varsa
    once o gosterilir (look); yoksa cumle bugunku gibi is olur."""
    if want.side != "supply" or want.sale or not want.words:
        return False
    g = actions.guess(text)
    a = actions.get(g[0]) if g else None
    if a is None:                                                 # islem soylenmedi: yalniz seyin adi
        return directory.said(text) is None
    return a.side == "demand" and a.flow == "quote" and not a.local


def _in_stock(row: dict) -> bool:
    """Saticinin stokla satisa koydugu urun. Kartla odemenin o an acik olmasi aranmaz: kapaliyken de urun gorunur."""
    items = ((row["attributes"] or {}).get("order") or {}).get("items") or []
    return bool(items) and items[0].get("stock") != 0


async def search(conn: AsyncConnection, owner_id: UUID, text: str, drop: set[str] | None = None, *, strict: bool = True) -> dict | None:
    """Sohbete konacak liste blogu (screens.blocks.Results) ya da None. strict: cumlenin liste istegi oldugundan emin
    olunmadikca None (karar bugunku gibi modelindir); kisinin elindeki listeyi daraltmasinda gerekmez."""
    return (await look(conn, owner_id, text, drop, strict=strict))[0]


class Looked(NamedTuple):
    """empty: cumle bir arama ama yayinda buna uyan ya da yakin hicbir kayit yok (kisiye soylenir).
    sure: cumlenin butun sozcukleri anlasildi ve aranan, turun kendi adi ya da kaydin adi. Turun icindeki bir seyse ("tişört")
    baska yazilislarini ("t-shirt") model bilir. Degilse ("kayıp kolyemi arıyorum") liste ancak niyet de almaksa gosterilir."""
    hit: dict | None
    empty: bool = False
    sure: bool = True


def _own_thing(m: Matcher) -> bool:
    """Aranan seyi "-m" iyeligiyle anlatiyor ("kolyemi arıyorum"): kendi esyasi olabilir. "takımı" degil: takım bir addir."""
    said = set(tokens(m.said.text))
    names = {t for r in m.recs for t in r.head} | {t for k in catalog.current().types for t in _type_words(k)}
    return any(re.fullmatch(r"\w{2,}m[iu]", t) and t[:-1] not in names and any(t.startswith(a[:-1]) for w in m.want.words if m._names(w) for a in w.alts)
               for t in said)


def _asks(text: str) -> bool:
    """"saat kaç", "kolye nasıl": adi gecen seyi aramiyor, bir sey soruyor olabilir."""
    toks = tokens(text)
    return any(toks[i:i + len(p)] == list(p) for p in book()["asks"] for i in range(len(toks)))


async def look(conn: AsyncConnection, owner_id: UUID, text: str, drop: set[str] | None = None, *, strict: bool = True) -> Looked:
    drop = drop or set()
    said = parse(text, _place(text))
    want = said.without(drop)
    listed, goods = not strict or _asks_list(text, want), strict and _asks_goods(text, want)
    if not listed and not goods:
        return Looked(None)
    rows = await _pool(conn, want)
    m = await asyncio.to_thread(lambda: Matcher(said, [r for row in rows for r in records(row, owner_id)], drop))      # yuzlerce aday: istekleri bekletmesin
    local = any(actions.is_local(g[0]) for g in [actions.guess(text)] if g)
    empty = bool(listed and want.side == "supply" and (want.cue or want.bounds) and not local)
    if strict and m.acts:                                         # "tıraş olacağım" tıraş makinesi aratmaz: ne istedigini model okur
        return Looked(None, empty and not m.recs)
    known = bool(m.recs and m.subject())
    goods = goods and known and not (listed and _clear(m))                  # olcutu olan cumle zaten liste ister
    if not known or strict and not _clear(m, goods):
        return Looked(None, empty and (not m.recs or bool(m.unknown)))
    fits, order = await asyncio.to_thread(lambda: _sorted(m.fits(), m.want))
    seen: Counter[str] = Counter()
    good, near = [], []
    for f in sorted(fits, key=lambda f: f.rec.own):               # kendi kaydin en sonda
        seen[f.rec.id] += 1
        if seen[f.rec.id] <= PER_PAGE:
            (near if f.why else good).append(f)
    if goods:                                                     # olcut soylenmedi: yalniz satistaki urunler
        shop = {str(r["id"]) for r in rows if _in_stock(r)}
        good = [f for f in good if f.rec.id in shop]
        near = [f for f in near if f.rec.id in shop and any(w.types for w in m.want.words)] if not good else []
        if not good and not near:
            return Looked(None)                                   # satista bir sey yok: is acilir
    if not good and not near:
        return Looked(None, empty)
    if strict and not good and local:
        return Looked(None)                                       # yerinde yapilan iste yakin kayit yerine isin kendisi
    if strict and not good and _far(m, near, rows):
        return Looked(None)                                       # yer soylendi, kayitlar baska ilde: oranin rehberi cevaplar (answers)
    chips = _chips(m)
    found, close = [_item(f) for f in good[:MAX_ITEMS]], [_item(f) for f in near[:MAX_NEAR]]
    await _buyable(conn, m, {str(r["id"]): r for r in rows}, [*found, *close])
    await _checked(conn, {str(r["id"]): r for r in rows}, [*found, *close])
    whole = not drop and want.parts == 1 and not re.search(r"[,.;:\n]", text)
    return Looked({"type": "results", "id": "find", "q": text[:600], "drop": sorted(drop), "chips": chips,
            "items": found, "near": close, "total": len(good), **({"more": True} if len(rows) >= pool_size(want) else {}), "order": order,
            "side": want.side, "start": text[:300] if whole else _sentence(m, chips),
            **({"missed": [w.alts[0][:40] for w in m.unknown][:3]} if m.unknown else {})}, sure=not m.unknown and not (goods and m.inside) and not _own_thing(m) and not (strict and _asks(text)))


def _far(m: Matcher, near: list[Fit], rows: list[dict]) -> bool:
    """Kisi yerini soyledi ve rehberde karsiligi olan bir is ariyor; yayindakilerin hepsi baska ilde (ya da yeri yazmiyor) ve kargoyla gelecek
    urun degil: onlari dizmek yerindeki isletmelerin onunu kapatir."""
    from app.places.trades import by_key, trade_for

    city = (m.want.place or {}).get("city")
    t = trade_for(m.want.text) if city else None
    if t is None or not t.cats or by_key(t.key) is None:
        return False
    shop = {str(r["id"]) for r in rows if _in_stock(r)}
    return all(f.rec.area.get("city") != city and f.rec.id not in shop for f in near)


async def for_sale(conn: AsyncConnection, rows: list[dict]) -> dict[str, str | None]:
    """Su an kartla satin alinabilen kayitlar ve dogrulanmis saticilarinin adi (rows: id, owner_id, attributes)."""
    from app.agent import sellers

    who: dict[UUID, tuple[bool, str | None]] = {}
    out: dict[str, str | None] = {}
    for r in rows:
        o = (r["attributes"] or {}).get("order") or {}
        if "terms" not in o or not o.get("items") or o["items"][0].get("stock") == 0:
            continue
        if r["owner_id"] not in who:
            s = await sellers.public(conn, r["id"])
            who[r["owner_id"]] = (await sellers.closed(conn, s) is None, (s or {}).get("title"))
        if who[r["owner_id"]][0]:
            out[str(r["id"])] = who[r["owner_id"]][1]
    return out


async def _checked(conn: AsyncConnection, rows: dict[str, dict], items: list[dict]) -> None:
    """Sahibinin mesleki belgesi onayliysa isareti (138). Sirayi degistirmez."""
    from app import licenses

    docs = await licenses.marks(conn, [rows[x["listing_id"]] for x in items if x["listing_id"] in rows])
    for x in items:
        x.update(docs.get(x["listing_id"], {}))


async def _buyable(conn: AsyncConnection, m: Matcher, rows: dict[str, dict], items: list[dict]) -> None:
    """Kartla satilan kayitlara "Satin al" isareti ve cumlede gecen secenekler ("siyah M beden" -> Renk Siyah, Beden M)."""
    sale = await for_sale(conn, [rows[x["listing_id"]] for x in items if not x.get("own")])
    for x in items:
        if x["listing_id"] not in sale:
            continue
        x["buy"] = True
        a = rows[x["listing_id"]]["attributes"] or {}
        said = [alt for w in m.said.words if not w.neg for alt in w.alts]
        picks = {p["id"]: [v for v in p["values"] if " ".join(tokens(v)) in said] for p in (a.get("product") or {}).get("options") or []}
        if picks := {k: v[0] for k, v in picks.items() if len(v) == 1}:
            x["picks"] = picks


def _clear(m: Matcher, goods: bool = False) -> bool:
    """Cumlenin tamami anlasildi mi ve seyin adindan baska bir olcut var mi. Taninmayan sozcuk ancak aranan seyi
    niteliyorsa (ondan once) kabul edilir: "temiz mavi bmw" evet, "mavi bmw farı" hayir (aranan far)."""
    named = [i for i, w in enumerate(m.want.words) if not w.neg and m._names(w)]
    at = int(m.want.words[named[-1]].key[1:])
    if len(m.unknown) > 1 or any(int(w.key[1:]) > at for w in m.unknown):
        return False
    return goods or bool(m.want.bounds or m.want.cue or m.want.side == "demand" or m.want.sort or m.want.place or any(not m._names(w) or w.neg for w in m.want.words))


async def narrow(conn: AsyncConnection, owner_id: UUID, before: str, text: str, drop: set[str] | None = None) -> dict | None:
    """Ekrandaki listeden sonra yazilan kisa ek: "dizel olsun", "600 bine kadar". Kendi basina bir sey soyluyorsa (baska
    marka, baska tur) ya da olcut tasimiyorsa None."""
    want = parse(text, _place(text))
    if len(want.words) > 3 or not (want.words or want.bounds or want.place or want.sort):
        return None
    g = actions.guess(text)
    if g and (a := actions.get(g[0])) and (a.side == "supply" or a.flow != "quote" or a.local):
        return None
    old = parse(before, _place(before)).without(drop or set())
    m = Matcher(want, [r for row in await _pool(conn, old) for r in records(row, owner_id)])
    if m.unknown or m.acts or m.subject():
        return None
    return await search(conn, owner_id, f"{before.rstrip('; ')}; {text}", drop, strict=False)


def rank(rows: list[dict], text: str) -> list[int]:
    """Suren isin onerileri: her satir icin kac olcut tutmuyor (0: hepsi tutuyor). Siralama icindir, satir elenmez."""
    want = parse(text, _place(text))
    recs = [records(row) for row in rows]
    ms = Matcher(want, [r for rs in recs for r in rs])
    return [min(((len(f.why) + (10 if f.out else 0)) for r in rs if r.side == want.side for f in [ms.fit(r)]), default=20) for rs in recs]


EMPTY = "Şu an yayında buna uyan bir ilan yok. Aramanı iş olarak açtım; yayına alırsan satan ya da sunanlar görüp sana ulaşabilir."


def reply(b: dict) -> str:
    what = "talep" if b["side"] == "demand" else "ilan" if not any(x.get("page") for x in (*b["items"], *b["near"])) else "kayıt"
    n = b["total"]
    if n:
        many = "en az " if b.get("more") else ""
        return f"Buna uyan {many}{n} {what} var; {b['order']} sıraladım." if n > 1 else f"Buna uyan {many}1 {what} var."
    return f"Şu an buna tam uyan {what} yok. En yakınlarını, neyi tutmadığını yazarak sıraladım."
