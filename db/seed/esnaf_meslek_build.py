"""Esnaf ve sanatkar meslek kollari tohumu: Ticaret Bakanligi Excel listesinden db/seed/esnaf_meslek.json.

Kaynak: T.C. Ticaret Bakanligi, Esnaf ve Sanatkarlar Genel Mudurlugu "Sektor - Meslek - NACE Kodlari"
listesi (esnafkoop.ticaret.gov.tr). Sutunlar: SEKTOR KODU, SEKTOR TANIM, MESLEK KODU, MESLEK TANIM,
NACE REV. 2.1 KODU, NACE REV.2.1 TANIM. 2026.03 surumunde G/H sutunlarinda ("GUNCEL") ayrica tum guncel
NACE Rev. 2.1 listesi durur; o liste meslek kollarina bagli degildir, aktarilmaz (yalniz denetlenir).

Kullanim (depo klasorunden; openpyxl gerekir: pip install '.[etl]'):
    python db/seed/esnaf_meslek_build.py "Sektor Meslek Nace Kodlari_2026.03.xlsx" --version 2026.03
Cikti: db/seed/esnaf_meslek.json (027_esnaf_meslek.sql bunu yukler). Dosya bozuksa hicbir sey yazilmaz.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent / "esnaf_meslek.json"
HEADER = ("SEKTOR KODU", "SEKTOR TANIM", "MESLEK KODU", "MESLEK TANIM", "NACE REV. 2.1 KODU", "NACE REV.2.1 TANIM")
SECTOR_RE = re.compile(r"^[A-Z]$")
JOB_RE = re.compile(r"^([A-Z])\.(\d{2})$")
NACE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{2}$")
_LOWER = str.maketrans({"I": "ı", "İ": "i"})


def tr_lower(s: str) -> str:
    return s.translate(_LOWER).lower()


def sentence(s: str) -> str:
    """'AĞAÇ İŞLERİ' -> 'Ağaç işleri' (Turkce I/İ dogru)."""
    t = tr_lower(" ".join(s.split()))
    head = {"i": "İ", "ı": "I"}.get(t[:1], t[:1].upper())
    return head + t[1:]


def clean(v) -> str:
    return " ".join(str(v).split()) if v is not None else ""


def build(rows: list[tuple], version: str, file_name: str) -> dict:
    head = tuple(clean(c).upper() for c in rows[0][:6])
    if head != HEADER:
        raise ValueError(f"beklenmeyen baslik: {head}")
    sectors: dict[str, dict] = {}
    jobs: dict[str, dict] = {}
    seen: dict[str, str] = {}
    for n, r in enumerate(rows[1:], start=2):
        sc, sl, jc, jl, nc, nl = (clean(c) for c in (tuple(r) + (None,) * 6)[:6])
        if not any((sc, jc, nc)):
            continue
        m = JOB_RE.match(jc)
        if not (SECTOR_RE.match(sc) and m and m.group(1) == sc and NACE_RE.match(nc) and sl and jl and nl):
            raise ValueError(f"satir {n} bozuk: {(sc, jc, nc)}")
        if nc in seen and seen[nc] != jc:
            raise ValueError(f"satir {n}: NACE {nc} iki meslek kolunda ({seen[nc]}, {jc})")
        seen[nc] = jc
        s = sectors.setdefault(sc, {"key": f"esnaf_{sc.lower()}", "code": sc, "label": sentence(sl),
                                    "official_label": sl})
        if s["official_label"] != sl:
            raise ValueError(f"satir {n}: sektor {sc} adi tutarsiz")
        j = jobs.setdefault(jc, {"key": f"esnaf_{sc.lower()}{m.group(2)}", "code": jc, "label": jl,
                                 "parents": [s["key"]], "nace": {}})
        if j["label"] != jl:
            raise ValueError(f"satir {n}: meslek {jc} adi tutarsiz")
        j["nace"][nc] = nl
    for j in jobs.values():
        j["nace"] = dict(sorted(j["nace"].items()))
    return {
        "_note": ("Esnaf ve sanatkar meslek kollari (027). Kaynak: T.C. Ticaret Bakanligi Esnaf ve Sanatkarlar "
                  "Genel Mudurlugu Sektor-Meslek-NACE listesi. Bu dosya esnaf_meslek_build.py ile uretilir; "
                  "elle duzenlemeyin. Sektor (kind 'sector') -> meslek kolu (kind 'occupation', parents) -> "
                  "NACE Rev. 2.1 kodlari (nace: {kod: tanim}). Sektore ozel kod yoktur; liste veridir."),
        "source": {"publisher": "T.C. Ticaret Bakanlığı, Esnaf ve Sanatkârlar Genel Müdürlüğü",
                   "title": "Sektör - Meslek - NACE Kodları", "version": version, "file": file_name,
                   "classification": "NACE Rev. 2.1"},
        "sectors": sorted(sectors.values(), key=lambda s: s["code"]),
        "occupations": sorted(jobs.values(), key=lambda j: j["code"]),
    }


def main(argv: list[str] | None = None) -> int:
    import openpyxl

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("xlsx")
    ap.add_argument("--version", required=True, help="liste surumu, or. 2026.03")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)
    ws = openpyxl.load_workbook(a.xlsx, read_only=True, data_only=True).worksheets[0]
    rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
    data = build(rows, a.version, Path(a.xlsx).name)
    current = {clean(r[6]) for r in rows[1:] if len(r) > 7 and r[6]}
    if current:
        missing = sorted({c for j in data["occupations"] for c in j["nace"]} - current)
        print(f"uyari: guncel NACE listesinde olmayan kodlar: {missing}" if missing else "guncel NACE listesi: tamam",
              file=sys.stderr)
    Path(a.out).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    n = sum(len(j["nace"]) for j in data["occupations"])
    print(f"{len(data['sectors'])} sektor, {len(data['occupations'])} meslek kolu, {n} NACE kodu -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
