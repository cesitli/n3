"""Kanun ve emsal karar: "kanuna aykiri mi" sorusunu bizim yazdigimiz kural degil, kanunun kendisi yanitlar.

- Maddeler db/seed/laws/*.json'dadir (resmi metin, app/seeds/mevzuat.py yeniler). Arama bellektedir: once anilan madde
  ("TCK 204"), sonra konunun sozcukleri. Kanun adi kodda yazmaz, listesi db/seed/rules/kanunlar.json'dadir.
- Emsal kararlar soruldugu anda Yargitay'in herkese acik karar aramasindan gelir (cases.py).
- Okunmayan madde ve karar anilamaz (unread): modelin aklindan yazdigi madde numarasi yanlis olabiliyor.
Hukuki gorus degildir; cevap maddeyi gosterir, karar kisinindir.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from app.lexicon import SEED_DIR
from app.places.tr import fold

SHOWN, CHARS = 5, 1700
_STOP = frozenset("bir ve ile bu da de icin olan olarak veya ya gibi kadar gore her ne mi mu nasil neden hakkinda kanun kanunu madde maddesi suc yasal yasak".split())


@dataclass(frozen=True)
class Article:
    code: int           # kanun numarasi
    law: str            # ekranda yazan kisa ad ("TCK")
    name: str
    no: str
    title: str
    text: str
    url: str
    read: str
    path: str           # sitedeki sayfasi

    @property
    def ref(self) -> str:
        return f"{self.law} md. {self.no}"

    def data(self) -> dict:
        return {"madde": self.ref, "kanun": self.name, **({"baslik": self.title} if self.title else {}),
                "metin": self.text[:CHARS] + (" ..." if len(self.text) > CHARS else ""), "okundugu_gun": self.read}


def _stems(text: str) -> list[str]:
    return [w[:6] for w in fold(text).split() if len(w) >= 3 and w not in _STOP and not w.isdigit()]


@lru_cache(maxsize=1)
def _index() -> tuple[list[Article], list[Counter[str]], dict[str, float], dict[str, str]]:
    arts: list[Article] = []
    names: dict[str, str] = {}
    for p in sorted((SEED_DIR / "laws").glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        short = d["short"][0]
        for n in (*d["short"], d["name"], str(d["no"])):
            names[fold(n)] = short
        seen: Counter[str] = Counter()          # ayni numara iki kez olabilir (gecici maddeler, degistirilen hukumler)
        for a in d["articles"]:
            slug = fold(a["no"].replace("/", " ")).replace(" ", "-")
            seen[slug] += 1
            path = f"/kanun/{d['no']}-{slug}" + (f"-{seen[slug]}" if seen[slug] > 1 else "")
            arts.append(Article(d["no"], short, d["name"], a["no"], a.get("title", ""), a["text"], d["url"], d["read"], path))
    bags = [Counter(_stems(a.text)) + Counter({w: 4 * n for w, n in Counter(_stems(a.title)).items()}) for a in arts]
    df = Counter(w for b in bags for w in b)
    return arts, bags, {w: math.log(1 + len(arts) / n) for w, n in df.items()}, names


def by_path(path: str) -> Article | None:
    return next((a for a in _index()[0] if a.path == path), None)


def laws() -> list[str]:
    return list(dict.fromkeys(_index()[3].values()))


@lru_cache(maxsize=1)
def _cite() -> re.Pattern[str]:
    names = sorted(_index()[3], key=len, reverse=True)
    n = "|".join(re.escape(x) for x in names)
    # "TCK 204", "TCK md. 204/1", "Türk Ceza Kanunu'nun 157. maddesi", "6098 sayılı Türk Borçlar Kanunu'nun 299 uncu maddesi"
    return re.compile(rf"\b({n})(?: sayili)?(?: (?:turk )?[a-z ]{{0,40}}?kanun[a-z]*)?(?: (?:n[iu]n|in|un|n))?(?: (?:madde|md|m))? (ek |gecici )?(\d{{1,4}})\b(?! sayili)(?!\d)")


def cited(text: str) -> list[tuple[str, str]]:
    """Metinde anilan maddeler: [("TCK", "204")]."""
    names = _index()[3]
    return list(dict.fromkeys((names[m.group(1)], (m.group(2) or "").strip().capitalize() + (" " if m.group(2) else "") + m.group(3))
                              for m in _cite().finditer(fold(text))))


def find(ask: str, refs: str = "", limit: int = SHOWN) -> list[Article]:
    """Anilan maddeler once, sonra konuya en cok uyanlar."""
    arts, bags, idf, _ = _index()
    want = cited(f"{refs} {ask}")
    first = [a for law, no in want for a in arts if a.law == law and a.no == no]
    q = Counter(_stems(ask))
    if not q:
        return first[:limit]
    avg = sum(sum(b.values()) for b in bags) / max(1, len(bags))
    scored = []
    for a, b in zip(arts, bags, strict=True):
        hit = [w for w in q if b.get(w)]
        if not hit:
            continue
        size = 1.2 * (0.25 + 0.75 * sum(b.values()) / avg)
        s = sum(idf[w] * b[w] * 2.2 / (b[w] + size) for w in hit) * (len(hit) / len(q)) ** 0.5
        scored.append((s, a))
    scored.sort(key=lambda x: -x[0])
    top = scored[0][0] if scored else 0
    rest = [a for s, a in scored if a not in first and s >= 0.45 * top]
    return (first + rest)[:limit]


_CASE = re.compile(r"\b(\d{4})\s*/\s*(\d{1,6})\b")


def unread(reply: str, known: str) -> bool:
    """Cumle, okunmamis bir maddeyi ya da karari aniyor mu."""
    ok = set(cited(known))
    if any((law, no) not in ok for law, no in cited(reply)):
        return True
    return bool(re.search(r"\b(?:Yargıtay|Danıştay|Daire|esas|karar)\b|\b[EK]\.", reply)) and any(
        f"{int(y)}/{int(n)}" not in known.replace(" ", "") for y, n in _CASE.findall(reply))


__all__ = ["Article", "by_path", "cited", "find", "laws", "unread"]
