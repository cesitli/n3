"""Veri tohumu paketleri (049_seeds.sql): dis kaynaktan sozluk kaydi ureten yardimcilar.

Paket = {"source": {...}, "records": [...]} -> db/seed/sources/<kaynak>.json. Uretici betikler (tsb.py,
wikidata.py) kaynagin dosyasini ya da sorgusunu okur, bu modulle paketi yazar; veritabanina yazan yalniz
049'daki core.seed_apply'dir. Kaynaga ozgu ayristirma ayarlari kodda degil db/seed/rules/*.json icindedir.

Secenek kaydinin degeri (k) uygulamadaki secenek anahtariyla ayni kuralla katlanir (app.agent.options.key):
kullanicinin karttan sectigi "Fiat" ile tohumdaki "FIAT" ayni kayittir, sayac birlesir.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.agent.options import key

ROOT = Path(__file__).resolve().parent.parent.parent
SOURCES = ROOT / "db" / "seed" / "sources"
RULES = ROOT / "db" / "seed" / "rules"


def rules(name: str) -> dict:
    return json.loads((RULES / f"{name}.json").read_text(encoding="utf-8"))


def title(word: str, keep: set[str] | frozenset[str] = frozenset()) -> str:
    """'ALFA' -> 'Alfa', 'X-TRAIL' -> 'X-Trail', 'ID.BUZZ' -> 'ID.Buzz' (keep'te ID varsa); rakamli kisa kodlar
    (XC60, Q3, T10X), iki harfli kisaltmalar (TT, RS) ve keep listesindekiler buyuk harf kalir. Kaynak adlari yabanci oldugu icin I -> i (Turkce
    ı degil)."""
    if not word.isupper():
        return word
    parts = re.split(r"([-.])", word)
    out = []
    for p in parts:
        if p in ("-", ".", "") or p in keep or len(p) <= 2:
            out.append(p)
        elif any(c.isdigit() for c in p):
            out.append(p if len(re.sub(r"[^A-Za-z]", "", p)) <= 3 else p[:1] + p[1:].lower())
        else:
            out.append(p[:1] + p[1:].lower())
    return "".join(out)


def label(text: str, keep: set[str] | frozenset[str] = frozenset()) -> str:
    return " ".join(title(w, keep) for w in text.split())[:60]


def option(type_key: str, field: str, field_label: str, value_label: str, *, under: tuple[str, str] | None = None,
           rank: int | None = None, refs: dict | None = None) -> dict | None:
    """Tek secenek kaydi; deger katlanamiyorsa (bos) None."""
    k = key(value_label)
    if not k:
        return None
    uf, uk = under or ("", "")
    rec = {"kind": "option", "key": ".".join((type_key, field, uk, k)), "type": type_key, "field": field,
           "field_label": field_label, "k": k, "label": value_label[:60]}
    if uf:
        rec |= {"under_field": uf, "under_k": uk}
    if rank is not None:
        rec["rank"] = max(1, min(int(rank), 100000))
    if refs:
        rec["refs"] = refs
    return rec


def write(source: dict, records: list[dict], note: str) -> Path:
    """Paketi yaz (anahtarlar tekil, sirali; her kayit tek satir: buyuk paketler kucuk kalir, farklar okunur).
    Kayit yoksa yazmaz."""
    if not records:
        raise SystemExit("kayit yok, paket yazilmadi")
    seen: dict[tuple[str, str], dict] = {}
    for r in records:
        seen.setdefault((r["kind"], r["key"]), r)
    out = SOURCES / f"{source['key']}.json"
    head = json.dumps({"_note": note, "source": source}, ensure_ascii=False, indent=1)[:-2]
    body = ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in seen.values())
    out.write_text(f'{head},\n "records": [\n{body}\n ]\n}}\n', encoding="utf-8")   # kayit basina bir satir
    return out
