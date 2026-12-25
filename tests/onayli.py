"""docs/Onayli-Ekranlar.md ile denemeleri baglar: @onayli("kimlik")."""
from __future__ import annotations

import re
from pathlib import Path

DOSYA = Path(__file__).resolve().parents[1] / "docs/Onayli-Ekranlar.md"
SATIR = re.compile(r"^- `([a-z0-9-]+)`: (.+)$", re.M)
KAYITLI: dict[str, list[str]] = {}


def satirlar(metin: str | None = None) -> dict[str, str]:
    return dict(SATIR.findall(DOSYA.read_text(encoding="utf-8") if metin is None else metin))


def onayli(*kimlikler: str):
    def isaretle(fn):
        for k in kimlikler:
            KAYITLI.setdefault(k, []).append(fn.__name__)
        return fn
    return isaretle
