"""Ayni urun baska tedarikcide de var mi (Anayasa 13.19 k).

Barkod belirleyicidir: gecerli GTIN aynisa urun aynidir. Barkod yoksa ada ve resme bakilip satici icin oneri cikar;
kendiliginden birlestirilmez, satici "ayni" deyince urun var olan ilana baglanir, "farkli" deyince ayri ilan olur.
"""
from __future__ import annotations

import io
import re
from collections import defaultdict
from uuid import UUID

from app.places.tr import fold

SURE, MAYBE = 0.6, 0.4      # adlarin ortak sozcuk orani: ustunde sorulur; arasinda yalniz resim de tutuyorsa sorulur
NEAR = 10                   # iki resmin parmak izinde (64 bit) en cok bu kadar fark
MOST = 60                   # bir okumada en cok oneri


def gtin(v: str) -> str | None:
    """Gecerli barkod: 8, 12, 13 ya da 14 hane, denetim hanesi tutar. Firmanin kendi ic kodu (2 ile baslayan, 02, 04) alinmaz."""
    t = re.sub(r"[\s-]", "", v or "")
    if not re.fullmatch(r"\d{8}|\d{12,14}", t) or len(set(t)) < 3:
        return None
    if sum(int(c) * (3 if n % 2 == 0 else 1) for n, c in enumerate(reversed(t[:-1]))) % 10 != (10 - int(t[-1])) % 10:
        return None
    full = t.zfill(14)
    if full[1] == "2" and len(t) != 8 or full[1:3] in ("02", "04") or len(t) == 8 and t[0] in "02":
        return None
    return full.lstrip("0").zfill(13) if len(t) > 8 else t


def words(name: str) -> frozenset[str]:
    return frozenset(w for w in re.findall(r"[a-z0-9]+", fold(name)) if len(w) > 1 or w.isdigit())


def _score(a: frozenset[str], b: frozenset[str]) -> float:
    """Ortak sozcuk orani. Sayilari celisen adlar ayni urun degildir: "iPhone 13" ile "iPhone 14", "500 ml" ile "750 ml"."""
    x, y = ({w for w in s if any(c.isdigit() for c in w)} for s in (a, b))
    if not (x <= y or y <= x):
        return 0.0
    return len(a & b) / (len(a | b) or 1)


class Names:
    """Oteki tedarikcilerin ilandaki urunleri; ada en yakini bulunur."""

    def __init__(self, have: dict[UUID, str]):
        self.at = {k: words(v) for k, v in have.items()}
        self.by: dict[str, set[UUID]] = defaultdict(set)
        for k, ws in self.at.items():
            for w in ws:
                self.by[w].add(k)

    def near(self, name: str, skip: set[UUID]) -> tuple[UUID, float] | None:
        ws = words(name)
        hits: dict[UUID, int] = defaultdict(int)
        for w in ws:
            for k in self.by.get(w, ()):
                hits[k] += 1
        best = max(((_score(ws, self.at[k]), str(k), k) for k, n in hits.items() if n > 1 and k not in skip), default=None)
        return (best[2], best[0]) if best and best[0] >= MAYBE else None


def mark(jpeg: bytes) -> int:
    """Resmin parmak izi: kucultulmus grinin yan yana farklari. Ayni resmin baska boyu ayni izi verir."""
    from PIL import Image

    with Image.open(io.BytesIO(jpeg)) as im:
        px = im.convert("L").resize((9, 8)).tobytes()
    return sum((px[r * 9 + c] > px[r * 9 + c + 1]) << (r * 8 + c) for r in range(8) for c in range(8))


def alike(a: int, b: int) -> bool:
    # Duz zeminli resim iz birakmaz; ondan sonuc cikmaz
    return min(a.bit_count(), b.bit_count()) > 5 and (a ^ b).bit_count() <= NEAR
