"""Cumledeki olcutler (Sozlesmeler 1.10): "sadece mavi renkli bmw 500000 e kadar" -> tutar en cok 500.000, "mavi", "bmw".

Model cagrilmaz. Burada tur, marka, renk, islem adi yazmaz: sinir ve siralama sozcukleri db/seed/search_words.json'dan,
birimler, alan adlari ve secenekler tur katalogundan gelir. Bir sozcugun hangi ozellik oldugu burada degil, kayitlara
bakilirken belli olur (find.py): "mavi" bir kayitta Renk alaninda gecer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, field_validator

from app import catalog
from app.catalog import _INFLECT, MONEY_UNITS
from app.lexicon import seed_json
from app.places.tr import fold

MAX_TEXT = 600
MAX_PICKS, MAX_NAMES = 6, 6
_MAP = str.maketrans({"²": "2", "₺": " tl ", "–": "-", "—": "-", "’": " ", "'": " ", "`": " ", "\n": ";"})
_TR = str.maketrans("çğıöşüâîûÇĞİÖŞÜÂÎÛI", "cgiosuaiucgiosuaiui")
_TOK = re.compile(r"\d+\+\d+|[a-z0-9]+(?:[.,]\d+)*|[;\-]")
_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_GLUED = re.compile(r"(\d+(?:[.,]\d+)*)([a-z]\w*)")
_SOFT = {"k": "g", "p": "b", "t": "d"}
_DERIVED = ("li", "lu", "lik", "luk")
YEARS = range(1950, 2051)


def plain(text: str | None) -> str:
    return (text or "").translate(_MAP).translate(_TR).lower()


def tokens(text: str | None) -> list[str]:
    return _TOK.findall(plain(text))


def number(tok: str) -> float | None:
    """"500.000" -> 500000, "1,5" -> 1.5, "2012" -> 2012; sayi degilse None."""
    if not _NUM.fullmatch(tok):
        return None
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", tok):
        return float(re.sub(r"[.,]", "", tok))
    try:
        return float(tok.replace(",", "."))
    except ValueError:
        return None


def same(a: str, b: str) -> bool:
    """Ayni sozcuk mu, ek farkiyla: "bmwler" ~ "bmw", "gomlegi" ~ "gomlek", "otomatikli" ~ "otomatik". Rakam iceren parca
    ("3+1", "128") yalniz kendisiyle; "320" ayrica "320i" ile."""
    if a == b:
        return True
    s, t = sorted((a, b), key=len)
    if any(c.isdigit() for c in s):
        return len(s) >= 3 and s.isdigit() and t.startswith(s) and t[len(s):].isalpha() and len(t) - len(s) <= 2
    if len(s) < 2 or any(c.isdigit() for c in t):
        return False
    if t.startswith(s):
        rest = t[len(s):]
    elif len(s) > 3 and s[-1] in _SOFT and t.startswith(s[:-1] + _SOFT[s[-1]]):
        rest = t[len(s):]
    else:
        return False
    if rest[:1] in ("y", "s") and s[-1] not in "aeiou":      # kaynastirma harfi unluden sonra gelir: "kolye", "kol" degildir
        return False
    return bool(_INFLECT.fullmatch(rest)) or len(s) > 2 and any(rest.startswith(d) and _INFLECT.fullmatch(rest[len(d):]) for d in _DERIVED)


@lru_cache(maxsize=1)
def book() -> dict:
    d = {k: v for k, v in seed_json("search_words.json").items() if k != "_note"}
    phrases = lambda ws: sorted((tuple(fold(w).split()) for w in ws), key=len, reverse=True)  # noqa: E731
    out: dict = {k: phrases(v) for k, v in d.items() if isinstance(v, list)}
    out["scales"] = {fold(k): v for k, v in d["scales"].items()}
    out["digits"] = {fold(k): v for k, v in d["digits"].items()}
    out["units"] = {fold(k): phrases(v) for k, v in d["units"].items()}
    out["sorts"] = {k: phrases(v) for k, v in d["sorts"].items()}
    return out


def acts(tok: str) -> str | None:
    """Sozcuk kisinin yapacagi isi mi soyluyor, ekinden: "olacagim" -> "does", ad da olabilen "olmak" -> "may_do", "kolye" -> None.
    Kokte en az iki harf kalir: "bacağım", "yorum" fiil degildir."""
    return next((k for k in ("does", "may_do") if any(tok.endswith(e) and len(tok) - len(e) >= 2 for (e,) in book()[k])), None)


def _at(toks: list[str], i: int, phrases, *, exact: bool = False) -> int:
    """toks[i:] bu sozcuklerden biriyle basliyorsa uzunlugu, yoksa 0."""
    for p in phrases:
        if len(toks) - i >= len(p) and all(toks[i + k] == w for k, w in enumerate(p[:-1])) \
                and (toks[i + len(p) - 1] == p[-1] or not exact and len(p[-1]) > 2 and same(p[-1], toks[i + len(p) - 1])):
            return len(p)
    return 0


def _all_fields() -> list[catalog.FieldDef]:
    out = []
    for t in catalog.current().types.values():
        out += [*t.fields, *t.listing.get("fields", ())]
    return out


def unit_key(unit: str | None) -> str | None:
    """Birimin ortak yazilisi: "m²", "metrekare" -> "m2"; "Kilometre" -> "km"."""
    toks = tokens(unit)
    if not toks:
        return None
    if toks[0] in MONEY_UNITS:
        return "money"
    return next((k for k, ps in book()["units"].items() if toks[0] == k or _at(toks, 0, ps)), toks[0])


def _phrases() -> list[tuple[str, ...]]:
    """Birden cok sozcuklu secenekler ("128 GB", "Slim fit", "Kısa kol"): cumlede bir butun olarak aranir."""
    return sorted({p for f in _all_fields() for o in f.options if 1 < len(p := tuple(tokens(o))) <= 3}, key=len, reverse=True)


def _type_names() -> list[tuple[str, ...]]:
    """Birden cok sozcuklu tur adlari ("Kol saati"): ilk sozcugu baska bir turun alan adi (gomlekte "Kol") sanilmasin."""
    names = (w for t in catalog.current().types.values() for w in (t.label, t.search_label, *t.item_words, *t.words) for w in (w or "").split(" / "))
    return sorted({p for w in names if len(p := tuple(tokens(w))) > 1}, key=len, reverse=True)


_narrow: tuple[object, dict[tuple[str, ...], set[str]]] | None = None


def narrow_names() -> dict[tuple[str, ...], set[str]]:
    """Son sozcugu ust turunun adi olan tur adlari ("İç giyim ve pijama": ust turu "Giyim") -> turler. Boyle bir ad butun olarak
    aranir: yalniz son sozcugu tutan kayit (pantolon) ya da aciklamasinda "için" gecen kayit aranan sey degildir."""
    global _narrow
    now = catalog.current()
    if _narrow is not None and _narrow[0] is now:                 # katalog degisene kadar bir kez kurulur
        return _narrow[1]
    out: dict[tuple[str, ...], set[str]] = {}
    for t in now.types.values():
        ups = {x for k in catalog.path(t.key)[1:] if (u := catalog.get(k)) for w in (u.label, u.search_label, *u.item_words) for x in tokens(w)}
        for w in (t.label, t.search_label, *t.item_words):
            for part in re.split(r" ve |[,/]", w or ""):
                if len(p := tuple(tokens(part))) > 1 and p[-1] in ups:
                    out.setdefault(p, set()).add(t.key)
    _narrow = (now, out)
    return out


def known_units() -> set[str]:
    return {k for f in _all_fields() if f.unit and (k := unit_key(f.unit))} | set(book()["units"])


@dataclass(frozen=True)
class Bound:
    """Sayisal sinir. unit: "money", "km"...; hint: alanin adindaki sozcuk ("model" yılı). Ikisi de yoksa sinirin neyin
    siniri oldugu kayda bakilinca belli olur (yil gibi bir sayi ve yil alani varsa o, yoksa tutar)."""
    key: str
    lo: float | None = None
    hi: float | None = None
    unit: str | None = None
    hint: str | None = None
    word: str | None = None      # yalniz sayi ("2012", "13"): yil alani olmayan kayitta sozcuk gibi aranir
    part: int = 0


@dataclass(frozen=True)
class Word:
    key: str
    alts: tuple[str, ...]        # "mavi veya siyah" -> ikisinden biri
    neg: bool = False            # "dizel olmasın"
    label: str | None = None     # yanindaki alan adi: "mavi renkli" -> "renk"
    part: int = 0
    types: frozenset[str] = frozenset()      # turun adi butun olarak soylendi ("iç giyim"): o turler
    named: bool = False          # kaydin adinda gecmeli: aciklamasinda ya da turunun adinda gecmesi yetmez (shelf.py)


class Pick(BaseModel):
    """Modelin sectigi raf: tur adi, urun adinda gecebilecek es anlamli adlar, urunde aranan ozellikler."""
    model_config = ConfigDict(extra="ignore")
    tur: str
    ad: list[str] = []
    ozellik: list[str] = []
    muadil: bool = False         # istenen seyin kendisi degil, onun isini goren baska bir urun

    @field_validator("muadil", mode="before")
    @classmethod
    def _yes(cls, v: object) -> bool:
        return v is True

    @field_validator("ad", "ozellik", mode="before")
    @classmethod
    def _few(cls, v: object) -> list[str]:
        v = [v] if isinstance(v, str) else v if isinstance(v, list) else []
        return [x[:40] for x in v if isinstance(x, str) and x.strip()][:MAX_NAMES]


@dataclass(frozen=True)
class Want:
    text: str
    words: tuple[Word, ...] = ()
    bounds: tuple[Bound, ...] = ()
    place: dict | None = None
    sort: tuple[str, str | None] | None = None   # ("asc" | "desc" | "new", None = tutar | alanin adi)
    side: str = "supply"         # aranan taraf: "mavi araba arayanlar" -> demand
    cue: bool = False            # "sadece", "listele": kisi acikca liste istiyor
    sale: bool = False           # "satılık": arayan da satan da yazar
    directed: bool = False       # "e kadar", "en az": sinir sozcugu var
    parts: int = 1

    def without(self, drop: set[str]) -> Want:
        return replace(self, words=tuple(w for w in self.words if w.key not in drop), bounds=tuple(b for b in self.bounds if b.key not in drop),
                       place=None if "place" in drop else self.place, sort=None if "sort" in drop else self.sort)


def _split(toks: list[str]) -> list[str]:
    """"500bin", "120m2", "500000e" -> ayri parcalar; "320i", "128gb" oldugu gibi kalir (128gb: secenek "128 GB")."""
    b, units = book(), known_units()
    out = []
    for t in toks:
        m = _GLUED.fullmatch(t)
        tail = m and m.group(2)
        if m and (tail in b["scales"] or tail in units or tail in MONEY_UNITS or (tail,) in b["suffixes"] or _scale(tail) or not tail[-1].isdigit() and len(tail) == 2):
            out += [m.group(1), tail]
        else:
            out.append(t)
    return out


def _scale(tok: str) -> float | None:
    return next((v for k, v in book()["scales"].items() if same(k, tok)), None)


def _quantity(toks: list[str], i: int) -> tuple[float, int, bool] | None:
    """(deger, uzunluk, carpanli mi): "500 bin", "1,5 milyon", "1 milyon 200 bin", "beş yüz bin", "bir buçuk milyon"."""
    b = book()
    j, total, cur, scaled, digits = i, 0.0, None, False, False
    while j < len(toks):
        t = toks[j]
        n = number(t)
        if n is not None:
            if cur is not None:
                break
            cur, digits = n, True
        elif cur is not None and _at(toks, j, b["half"], exact=True):
            cur += 0.5
        elif (cur is not None or t in b["scales"]) and (s := _scale(t)):
            if s == 100:
                cur = (cur or 1) * 100
            else:
                total, cur = total + (1 if cur is None else cur) * s, None
            scaled = True
        elif not digits and t in b["digits"] and (cur is None or cur >= 10):
            cur = (cur or 0) + b["digits"][t]
        else:
            break
        j += 1
    if j == i or not (digits or scaled):       # "altı", "bir": tek basina sayi sozcugu miktar degildir
        return None
    return total + (cur or 0), j - i, scaled


def _unit(toks: list[str], j: int, units: set[str]) -> tuple[str | None, int]:
    if j >= len(toks):
        return None, 0
    if any(same(m, toks[j]) for m in MONEY_UNITS):
        return "money", 1
    for k in units:
        if toks[j] == k or len(k) > 1 and same(k, toks[j]):
            return k, 1
        if n := _at(toks, j, book()["units"].get(k, ())):
            return k, n
    return None, 0


def _labels() -> dict[str, tuple[bool, bool]]:
    """Alan adlarindaki sozcukler -> (sayi alani mi, evet/hayir alani mi)."""
    b = book()
    yn = {p[0] for p in (*b["yes"], *b["no"])}
    out: dict[str, tuple[bool, bool]] = {}
    for f in _all_fields():
        binary = bool(f.options) and all(fold(o) in yn for o in f.options)
        for t in tokens(f.label):
            if len(t) > 2:
                was = out.get(t, (False, False))
                out[t] = (was[0] or f.type == "number", was[1] or binary)
    return out


def _label(tok: str, labels: dict) -> str | None:
    return next((k for k in labels if k == tok or len(tok) > 2 and same(k, tok)), None)      # "iç", "İçi" adli alan degildir


def parse(text: str | None, place: dict | None = None) -> Want:
    """place: cumledeki il/ilce (cagiran bulur; places.search)."""
    b, units, labels, phrases, types = book(), known_units(), _labels(), _phrases(), _type_names()
    narrow = narrow_names()
    narrow_by_len = sorted(narrow, key=len, reverse=True)
    toks = _split(tokens((text or "")[:MAX_TEXT]))
    here = set(fold(" ".join(str(v) for v in (place or {}).values() if v)).split())
    words: list[Word] = []
    bounds: list[Bound] = []
    sort, side, cue, sale, directed, part, i = None, "supply", False, False, False, 0, 0
    either = False
    alone: Word | None = None                                     # "kolye arıyorum": alan adi da olsa cumledeki tek ad odur

    def add(tok: str, key: str) -> None:
        nonlocal either
        if either and words and words[-1].part == part:
            words[-1] = replace(words[-1], alts=(*words[-1].alts, tok))
        else:
            words.append(Word(key, (tok,), part=part))
        either = False

    while i < len(toks):
        t = toks[i]
        if t == ";":
            part, either, i = part + 1, False, i + 1
            continue
        if t == "-":
            i += 1
            continue
        if n := _at(toks, i, phrases):
            words.append(Word(f"w{i}", (" ".join(next(p for p in phrases if _at(toks, i, [p]))),), part=part))
            i += n
            continue
        if n := _at(toks, i, narrow_by_len):
            p = next(p for p in narrow_by_len if _at(toks, i, [p]))
            words.append(Word(f"w{i}", (" ".join(p),), part=part, types=frozenset(narrow[p])))
            either, i = False, i + n
            continue
        if n := _at(toks, i, types):
            for k in range(i, i + n):
                if not _at(toks, k, b["filler"], exact=True):      # "Takı ve bijuteri": "ve" aranmaz
                    add(toks[k], f"w{k}")
            i += n
            continue
        if n := next((n for k, ps in b["sorts"].items() if (n := _at(toks, i, ps, exact=True)) and (found := k)), 0):
            sort = {"cheap": ("asc", None), "dear": ("desc", None), "new": ("new", None)}[found]
            cue, i = True, i + n
            continue
        # Sinir: [en fazla] sayi [carpan] [birim] [- sayi ...] [ek] [kadar | alti | ustu | arasi]
        pre = next(((d, n) for d, ps in (("hi", b["max_before"]), ("lo", b["min_before"])) if (n := _at(toks, i, ps, exact=True))), None)
        j = i + (pre[1] if pre else 0)
        q = _quantity(toks, j)
        if pre and q is None:
            # "en düşük kilometre", "en çok km": sayi yok, siralama
            way = "asc" if _at(toks, i, b["low"], exact=True) else "desc" if _at(toks, i, b["high"], exact=True) else None
            u, n = _unit(toks, j, units)
            hint = u or (_label(toks[j], labels) if j < len(toks) else None)
            if way and hint:
                sort, i = (way, None if hint == "money" else hint), j + max(n, 1)
                continue
        elif q is not None:
            got = _bound(toks, i, j, q, pre[0] if pre else None, units, labels, part, words)
            if got is not None:
                bound, i, said = got
                directed = directed or said
                bounds.append(bound)
                continue
        if (way := "asc" if (n := _at(toks, i, b["low"], exact=True)) else "desc" if (n := _at(toks, i, b["high"], exact=True)) else None):
            u, m = _unit(toks, i + n, units)
            nxt = toks[i + n] if i + n < len(toks) else ""
            hint = u or _label(nxt, labels) or ("money" if _at(toks, i + n, b["money"]) else None)
            if hint:
                sort, cue, i = (way, None if hint == "money" else hint), True, i + n + max(m, 1)
                continue
        if n := _at(toks, i, b["not"], exact=True):
            if words and words[-1].part == part:
                words[-1] = replace(words[-1], neg=True)
            i += n
            continue
        if n := _at(toks, i, b["or"], exact=True):
            either, i = True, i + n
            continue
        if n := _at(toks, i, b["cues"], exact=True):
            cue, i = True, i + n
            continue
        if n := _at(toks, i, b["seek"], exact=True):
            side, i = "demand", i + n
            continue
        if n := _at(toks, i, b["sale"], exact=True):
            sale, i = True, i + n
            continue
        n = _at(toks, i, b["filler"], exact=True) or _at(toks, i, b["money"]) or _at(toks, i, b["whom"])
        if n:
            i += n
            continue
        if any(same(h, t) for h in here) or t in MONEY_UNITS:
            i += 1
            continue
        lab = _label(t, labels)
        yn = _yes_no(t, labels)
        if yn is not None:
            words.append(Word(f"w{i}", (yn[0],), neg=not yn[1], label=yn[0], part=part))
        elif lab and (words or i + 1 < len(toks)):
            # "mavi renkli": alan adi bir onceki sozcugun hangi ozellik oldugunu soyler, kendisi aranmaz
            if words and words[-1].part == part and words[-1].label is None and words[-1].key == f"w{i - 1}" and not labels[lab][0]:
                words[-1] = replace(words[-1], label=lab)
            elif not labels[lab][0]:
                alone = alone or Word(f"w{i}", (t,), part=part)
        else:
            add(t, f"w{i}")
        i += 1
    words = words or ([alone] if alone else [])
    return Want(text=text or "", words=tuple(words), bounds=tuple(_last(bounds)), place=place, sort=sort, side=side, cue=cue, sale=sale,
                directed=directed, parts=part + 1)


def _yes_no(tok: str, labels: dict) -> tuple[str, bool] | None:
    """"eşyalı" / "eşyasız", "garantili" / "garantisiz": evet-hayir alaninin adi."""
    for k, (_, binary) in labels.items():
        if not binary:
            continue
        stem = re.sub(r"l[iu]$", "", k)
        if tok in (k, stem) or tok in (stem + "li", stem + "lu"):
            return k, True
        if tok in (stem + "siz", stem + "suz"):
            return k, False
    return None


def _bound(toks: list[str], start: int, j: int, q: tuple[float, int, bool], pre: str | None, units: set[str], labels: dict,
           part: int, words: list[Word]) -> tuple[Bound, int, bool] | None:
    b = book()
    v, n, scaled = q
    k = j + n
    unit, un = _unit(toks, k, units)
    if un == 1 and unit != "money" and toks[k] != unit and toks[k].endswith("i") and _quantity(toks, k + 1):
        unit, un = None, 0                      # "bmw 320 kilometresi 150 binden az": birim sonraki sayinin
    k += un
    hint = None

    def skip(k: int) -> int:
        nonlocal hint
        while k < len(toks):
            if (toks[k],) in b["suffixes"] or toks[k] == "ve":
                k += 1
            elif (lab := _label(toks[k], labels)) and labels[lab][0] and _way(toks, k + 1 + (toks[k + 1:k + 2] == ["ve"]))[0]:
                hint, k = lab, k + 1
            else:
                break
        return k

    # Aralik: "450-500 bin", "100 ile 150 bin km arası", "300 den 500 e kadar"
    k2 = k
    link = False
    while k2 < len(toks) and (toks[k2] == "-" or (toks[k2],) in b["join"] or (toks[k2],) in b["suffixes"]):
        link = link or toks[k2] == "-" or (toks[k2],) in b["join"] or toks[k2] in ("den", "dan", "ten", "tan")
        k2 += 1
    if link and (q2 := _quantity(toks, k2)):
        v2, n2, scaled2 = q2
        e = k2 + n2
        unit2, un2 = _unit(toks, e, units)
        e = skip(e + un2)
        way, wn = _way(toks, e)
        if toks[k] == "-" or way in ("range", "hi"):
            if scaled2 and not scaled and v < 1000:
                v *= next((s for s in sorted(b["scales"].values(), reverse=True) if s > 100 and v2 >= s), 1)
            return Bound(f"b{start}", min(v, v2), max(v, v2), unit or unit2 or _before(toks, start) or _plain_unit(hint, v, v2), hint, part=part), e + wn, True

    k = skip(k)
    way, wn = _way(toks, k)
    way = pre or way
    unit = unit or (None if hint else _before(toks, start))
    if hint is None and unit is None and start and (lab := _label(toks[start - 1], labels)) and labels[lab][0]:
        hint = lab
    year = unit is None and not scaled and v in YEARS and v == int(v)
    if way in ("lo", "hi"):
        return Bound(f"b{start}", v if way == "lo" else None, v if way == "hi" else None, unit or _plain_unit(hint, v), hint, part=part), k + wn, True
    if unit == "money" or scaled and unit is None or unit is None and hint is None and v >= 10000:
        return Bound(f"b{start}", None, v, "money", part=part), k, False           # "500 bin TL bmw": butce, ust sinir
    if unit:
        return Bound(f"b{start}", v * 0.9, v * 1.1, unit, part=part), k, False     # "120 m² daire": o civarda
    if hint or year:
        nxt = _label(toks[k], labels) if k < len(toks) else None
        if hint is None and nxt and labels[nxt][0]:                                # "2012 model"
            hint, k = nxt, k + 1
        return Bound(f"b{start}", v, v, None, hint, word=toks[j], part=part), k, False
    return None


def _plain_unit(hint: str | None, *vals: float) -> str | None:
    """Birimi yazilmayan sinir: yil olabilecek sayi disinda tutardir ("500000 e kadar")."""
    return None if hint or all(v in YEARS for v in vals) else "money"


def _before(toks: list[str], start: int) -> str | None:
    """Sayidan once birim ya da tutar sozcugu: "kilometresi 150 bin altı", "bütçem 500 bin"."""
    if not start:
        return None
    if _at(toks, start - 1, book()["money"]):
        return "money"
    return _unit(toks, start - 1, known_units())[0]


def _way(toks: list[str], k: int) -> tuple[str | None, int]:
    b = book()
    for way, ps in (("range", b["range"]), ("hi", b["max"]), ("lo", b["min"])):
        if n := _at(toks, k, ps):
            return way, n
    return None, 0


def _last(bounds: list[Bound]) -> list[Bound]:
    """Ayni seyin sinirini kisi yeniden soylediyse sonuncusu gecerlidir ("500 bine kadar" ... "600 bin olsun")."""
    out: list[Bound] = []
    for x in bounds:
        out = [y for y in out if (y.unit, y.hint) != (x.unit, x.hint) or y.part == x.part and (y.lo is None) != (x.lo is None)] + [x]
    return out


def interval(value: object) -> tuple[float, float, str | None] | None:
    """Kayittaki deger: "485.000 TL" -> (485000, 485000, "money"), "400000 - 550000 TL", "120.000 km". Sayi yoksa None."""
    toks = _split(tokens(str(value)))
    nums, unit, i = [], None, 0
    while i < len(toks):
        q = _quantity(toks, i)
        if q is None:
            u, n = _unit(toks, i, known_units())
            unit, i = unit or u, i + max(n, 1)
            continue
        nums.append(q[0])
        i += q[1]
    return (min(nums), max(nums), unit) if 0 < len(nums) <= 2 else None
