"""On suzgec sinyalleri (Anayasa 16.1, katman 0: kural). Veritabani: 026_signals.sql.

Niyet cikarimindan ONCE, modelsiz calisan Turkce anahtar kelime ipuclari: aciliyet, zaman, butce yonu, konum
bicimi. Sonuc bir karar degil ipucudur: modele "on_sinyaller" olarak gider (soylenmis olani yeniden sormasin)
ve talebin kaydina (constraints.signals) yazilir ki katmanin payi olculebilsin. Fiyat degildir.

Kelimeler kodda degil veridedir: core.nodes, owner_id NULL, kind='signal'. Tohum (db/seed/signals.json)
'proposed' yuklenir ve uygulama onu GORMEZ; katalog yoneticisi onayladikca devreye girer (en gec
REFRESH_SECONDS, katalogla ayni dongu). Etkin sinyal yoksa on suzgec hicbir sey yapmaz.

Eslesme katlanmis metinde kelime sinirlariyla yapilir; sonda * olan kelime Turkce ek alabilir
("mahalle*" -> "mahallemde"). Ayni yerdeki uzun ifade kisayi bastirir ("acelem yok" > "acele*").
Bir boyutta birden cok sinyal eslesirse agirligi yuksek olan kazanir.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from psycopg import AsyncConnection, errors

from app.places.tr import fold

log = logging.getLogger("n3.signals")

DIMENSIONS = {"urgency": "Aciliyet", "time": "Zaman", "budget": "Bütçe", "location": "Konum"}
_SELECT = """SELECT name, attributes FROM core.nodes
              WHERE owner_id IS NULL AND kind = 'signal' AND status = 'active'
              ORDER BY name"""


@dataclass(frozen=True)
class Signal:
    key: str
    label: str
    dimension: str
    value: str
    weight: float
    pattern: re.Pattern


def _pattern(words: list[str]) -> re.Pattern | None:
    alts = []
    for w in words:
        star = w.strip().endswith("*")
        f = fold(w.strip().rstrip("*"))
        if len(f) < 2:
            continue
        alts.append(re.escape(f) + ("[a-z0-9]*" if star else ""))
    if not alts:
        return None
    alts.sort(key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alts) + r")(?![a-z0-9])")


def make(key: str, a: dict) -> Signal | None:
    """Bozuk kayit atlanir (veritabani kurali zaten denetler; bu yalniz ikinci kilit)."""
    try:
        dim, words, weight = a["dimension"], a["words"], float(a["weight"])
        if dim not in DIMENSIONS or not isinstance(words, list) or not 0 <= weight <= 1:
            return None
        p = _pattern([w for w in words if isinstance(w, str)][:60])
        if p is None:
            return None
        return Signal(key=key, label=str(a["label"])[:80], dimension=dim, value=str(a["value"])[:30],
                      weight=weight, pattern=p)
    except (KeyError, TypeError, ValueError):
        return None


_active: tuple[Signal, ...] = ()


def active() -> tuple[Signal, ...]:
    return _active


def load(rows: list[tuple[str, dict]]) -> tuple[Signal, ...]:
    global _active
    _active = tuple(s for s in (make(k, a or {}) for k, a in rows) if s is not None)
    return _active


async def refresh(conn: AsyncConnection) -> int:
    """Etkin sinyalleri bellege alir. 026 yuklu degilse ya da okunamazsa onceki kopya kalir."""
    try:
        async with conn.transaction():
            cur = await conn.execute(_SELECT)
            rows = [(r["name"], r["attributes"]) for r in await cur.fetchall()]
    except (errors.UndefinedTable, errors.InsufficientPrivilege) as e:
        log.warning("on suzgec sinyalleri okunamadi: %s", e)
        return len(_active)
    return len(load(rows))


def detect(text: str, signals: tuple[Signal, ...] | None = None) -> dict:
    """Metinden boyut basina en guclu sinyal. Bos sozluk: ipucu yok.

    {"urgency": {"key": ..., "value": "high", "label": "Acil", "match": "acil", "weight": 0.7}, ...}
    """
    sigs = _active if signals is None else signals
    f = fold(text)
    if not f or not sigs:
        return {}
    hits = []   # (bas, son, sinyal, eslesen)
    for s in sigs:
        for m in s.pattern.finditer(f):
            hits.append((m.start(), m.end(), s, m.group(0)))
    # ayni boyutta, baska bir eslesmenin icinde kalan kisa eslesme duser ("acelem yok" icindeki "acele")
    kept = [h for h in hits if not any(o is not h and o[2].dimension == h[2].dimension and o[0] <= h[0]
                                       and h[1] <= o[1] and (o[1] - o[0]) > (h[1] - h[0]) for o in hits)]
    out: dict = {}
    for a, b, s, m in sorted(kept, key=lambda h: (-h[2].weight, h[0])):
        if s.dimension not in out:
            out[s.dimension] = {"key": s.key, "value": s.value, "label": s.label, "match": m, "weight": s.weight}
    return out


def for_model(found: dict) -> list[str]:
    """Modele giden kisa ipuclari: 'Aciliyet: Acil ("acil")'."""
    return [f"{DIMENSIONS[d]}: {v['label']} (\"{v['match']}\")" for d, v in found.items() if d in DIMENSIONS]


def for_record(found: dict) -> dict:
    """Talep kaydina: boyut -> sinyal anahtari (olcum icin; metin tasimaz)."""
    return {d: v["key"] for d, v in found.items()}
