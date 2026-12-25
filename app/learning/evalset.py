"""Altin degerlendirme kumesi (evals/niyet_v*.jsonl): her satir bir mesaj ve beklenen etiketleri.

  id        benzersiz ("n001")
  text      kullanicinin ilk mesaji (sentetik; kisisel veri yok)
  kind      beklenen is yolu: islem sozlugundeki talep yollari | offer_booking | smalltalk | answer | unclear
  also_ok   kabul edilen diger yollar (gercekten iki okunusu olan mesajlar icin)
  type      beklenen katalog turu (istege bagli); type_ok kabul edilen diger turler
  sensitive health | council | association (hassas konu; bu mesaj dis modele gonderilmez)
  vazgec    kullanici isi istemiyor (bos = false); care: kullanici duygusunu paylasiyor

Kume surumludur (16.7): etiket degisirse yeni dosya (niyet_v2) acilir, eski raporlar karsilastirilabilir kalir.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_SET = ROOT / "evals" / "niyet_v1.jsonl"
CHAT_KINDS = ("offer_booking", "smalltalk", "answer", "unclear")


@dataclass(frozen=True)
class Example:
    id: str
    text: str
    kind: str | None = None
    also_ok: tuple[str, ...] = ()
    type: str | None = None
    type_ok: tuple[str, ...] = ()
    sensitive: str | None = None
    vazgec: bool | None = None
    care: bool | None = None
    source: str = "gold"           # gold: elle yazilmis sentetik | dataset: anonim veri setinden
    extra: dict = field(default_factory=dict)

    def kind_ok(self, k: str | None) -> bool:
        return k is not None and (k == self.kind or k in self.also_ok)

    def type_match(self, t: str | None) -> bool:
        return t is not None and (t == self.type or t in self.type_ok)


def valid_kinds() -> set[str]:
    from app.actions import routes

    return set(routes()) | set(CHAT_KINDS)


def parse(d: dict, source: str = "gold") -> Example:
    return Example(id=str(d["id"]), text=str(d["text"]), kind=d.get("kind"), also_ok=tuple(d.get("also_ok") or ()),
                   type=d.get("type"), type_ok=tuple(d.get("type_ok") or ()), sensitive=d.get("sensitive"),
                   vazgec=d.get("vazgec"), care=d.get("care"), source=d.get("source") or source,
                   extra={k: v for k, v in d.items() if k in ("outcome", "confirmed", "month")})


def check(examples: list[Example]) -> list[str]:
    """Etiket hatalari (bos liste = gecerli): bilinmeyen yol, tur ya da hassas konu, yinelenen kimlik/metin."""
    from app import catalog
    from app.lexicon import LOCAL

    kinds, cats = valid_kinds(), {s.category for s in LOCAL.sensitive}
    errs: list[str] = []
    ids: set[str] = set()
    texts: set[str] = set()
    for e in examples:
        if e.id in ids:
            errs.append(f"{e.id}: kimlik yineleniyor")
        ids.add(e.id)
        key = " ".join(e.text.lower().split())
        if key in texts:
            errs.append(f"{e.id}: ayni metin iki kez")
        texts.add(key)
        for k in ([e.kind] if e.kind else []) + list(e.also_ok):
            if k not in kinds:
                errs.append(f"{e.id}: bilinmeyen yol {k}")
        for t in ([e.type] if e.type else []) + list(e.type_ok):
            if not catalog.get(t):
                errs.append(f"{e.id}: katalogda olmayan tur {t}")
        if e.sensitive and e.sensitive not in cats:
            errs.append(f"{e.id}: bilinmeyen hassas konu {e.sensitive}")
    return errs


def load(path: Path | str = DEFAULT_SET, source: str = "gold") -> list[Example]:
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    return [parse(d, source) for d in rows]


def digest(path: Path | str = DEFAULT_SET) -> str:
    """Kumenin izi: rapor hangi kumeyle uretildigini tasir."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]
