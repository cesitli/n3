"""Anonim orneklerden (034, core.learning_samples) egitim ve degerlendirme kayitlari. Saf fonksiyonlar; okuma ve
yazma export.py'dedir.

Bir is ornegi (scope=job) bir siniflama kaydi verir: kullanicinin ilk satiri -> is yolu (kind), tur, sonuc.
  confirmed  is bir sonucla kapandi (sonuc sozlugunde state=closed) ya da kullanici isin sorularini cevapladi:
             yol buyuk olasilikla dogruydu. Egitimde yalniz bunlar etiket sayilir; digerleri yalniz metindir.
Isten bagimsiz sohbet (scope=chat) kullanici satiri + asistan cevabi ciftleri verir (selam, hal hatir; ileride
kucuk modelin kisa cevaplari icin). Asistanin cumlesi de kumeye gore ayrilir.

Ayni metin iki kumede bulunmaz: degerlendirme kumesindeki ya da altin kumedeki (evals/) bir metnin aynisi egitim
dosyasina yazilmaz; bir kumede yinelenen metin bir kez yazilir ve kac kez goruldugu `n` ile tasinir.
"""
from __future__ import annotations

from typing import Any

from app.places.tr import fold

MAX_TEXT = 500


def norm(text: str) -> str:
    return " ".join(fold(text or "").split())


def _first_user(dialog: list[dict]) -> str | None:
    return next((str(d.get("t") or "") for d in dialog or [] if d.get("r") == "u" and d.get("t")), None)


def records(sample: dict[str, Any], split: str, month: str | None = None) -> tuple[list[dict], list[dict]]:
    """Ornek -> (siniflama kayitlari, sohbet ciftleri)."""
    if not isinstance(sample, dict):
        return [], []
    dialog = sample.get("dialog") if isinstance(sample.get("dialog"), list) else []
    base = {"split": split, **({"month": month} if month else {})}
    if sample.get("scope") == "job":
        text = _first_user(dialog)
        if not text:
            return [], []
        rec = {**base, "text": text[:MAX_TEXT], "kind": sample.get("kind") or None, "type": sample.get("type"),
               "outcome": sample.get("outcome"), "state": sample.get("state"),
               "confirmed": sample.get("state") == "closed" or bool(sample.get("answers")),
               "rounds": sample.get("rounds", 0)}
        return [{k: v for k, v in rec.items() if v is not None}], []
    pairs = []
    for i, d in enumerate(dialog[:-1]):
        nxt = dialog[i + 1]
        if d.get("r") == "u" and nxt.get("r") == "a" and d.get("t") and nxt.get("t"):
            pairs.append({**base, "text": str(d["t"])[:MAX_TEXT], "reply": str(nxt["t"])[:MAX_TEXT]})
    return [], pairs


def separate(rows: list[dict], held_out: set[str]) -> tuple[list[dict], list[dict], dict]:
    """Kumelere ayir, yinelenenleri birlestir, sizinti olmasin: degerlendirme ya da altin kumedeki metin egitime
    girmez. Donus: (egitim, degerlendirme, sayac)."""
    ev: dict[str, dict] = {}
    for r in rows:
        if r["split"] == "eval":
            k = norm(r["text"])
            if k in ev:
                ev[k]["n"] += 1
            else:
                ev[k] = {**r, "n": 1}
    blocked = held_out | set(ev)
    tr: dict[str, dict] = {}
    dropped = 0
    for r in rows:
        if r["split"] != "train":
            continue
        k = norm(r["text"])
        if k in blocked:
            dropped += 1
        elif k in tr:
            tr[k]["n"] += 1
        else:
            tr[k] = {**r, "n": 1}
    return list(tr.values()), list(ev.values()), {"leak_dropped": dropped}
