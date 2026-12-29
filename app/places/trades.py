"""Is turu <-> Overture kategori eslemesi: talep metninden is turu secimi.

Talep metnindeki sozcuk kokleri (katlanmis: "boyat", "musluk") bir is turunu secer; is turu
Overture `taxonomy.primary` kategorilerine baglanir. Iki kume vardir:
- `cats`: dogrudan o isi yapan isletmeler (boyaci = painting).
- `near`: genis kategoriler (insaat, tadilat); yalniz isletme adinda `name_words`'ten biri
  geciyorsa sayilir ("Hayal Yapı Dekorasyon" -> boya isi icin aday, "Mytaş" degil).
`avoid`: adda geciyorsa elenir ("Oto Kaporta Boya" boya isi icin aday degildir).

Turler kodda degil, veritabanindadir (kind='type' platform dugumleri, bkz. app/catalog.py ve
db/seed/catalog.json). Rehbere butun kategoriler aktarilir (etl.wanted). Katalogda uyan tur yoksa model
turu o anda kurar (app/agent/typebuild.py); kategorisi yazilmamis turun kategorisini model rehberde bulunanlardan
secer (app/agent/typeplaces.py).
"""
from __future__ import annotations

import re

from app.catalog import SERVICE_ROUTES, Trade, current, get, names_type
from app.places.tr import fold

__all__ = ["SERVICE_ROUTES", "Trade", "all_categories", "by_key", "name_has", "trade_for", "trades"]


def trades() -> tuple[Trade, ...]:
    return current().trades


def by_key(key: str | None) -> Trade | None:
    return get(key)


def all_categories() -> frozenset[str]:
    return current().all_categories


_SOFT = {"k": "g", "p": "b", "t": "d", "c": "c"}  # unsuz yumusamasi: musluk -> muslugum, dolap -> dolabi


def _starts(text: str) -> frozenset[str]:
    """Metindeki sozcuklerin butun baslangiclari: "klima" -> k, kl, ... klima. Kok aramasi tek bakista biter."""
    return frozenset(w[:n] for w in text.split() for n in range(1, len(w) + 1))


def _hits(stem: str, text: str, starts: frozenset[str]) -> bool:
    if " " in stem or not stem.isalpha():
        return f" {stem}" in f" {text}"
    return stem in starts or (stem[-1] in _SOFT and stem[:-1] + _SOFT[stem[-1]] in starts)


def trade_for(text: str, route: str | None = None) -> Trade | None:
    """Talep metninden is turu. Platformun kendi cumlesiyse turu bellidir; degilse en uzun/en cok kok eslesmesi
    kazanir, esitlikte tablodaki sira."""
    from app import directory   # dongusel ice aktarmayi onler

    if (own := directory.said(text)) and route in (None, own[0]) and own[1].cats and own[1] in current().trades:
        return own[1]
    t = fold(text)
    toks = _starts(t)
    best, best_score = None, 0
    for tr in current().trades:
        if route and route not in tr.routes:
            continue
        said = [s for s in tr.words if _hits(s, t, toks)]
        score = sum(map(len, said))
        if score > best_score and any(names_type(tr, s) for s in said):
            best, best_score = tr, score
    return best


def name_has(name: str, stems: tuple[str, ...]) -> bool:
    t = fold(name)
    toks = _starts(t)
    return any(_hits(s, t, toks) for s in stems)


def stem_regex(stems: tuple[str, ...]) -> str | None:
    """name_has'in veritabanindaki karsiligi (core.places_find): katlanmis adda sozcuk basinda aranacak kokler."""
    soft = [s[:-1] + _SOFT[s[-1]] for s in stems if s.isalpha() and s[-1] in _SOFT]
    return f"(^| )({'|'.join(re.escape(s) for s in dict.fromkeys([*stems, *soft]))})" if stems else None
