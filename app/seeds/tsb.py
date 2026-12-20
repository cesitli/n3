"""Otomobil marka/model tohumu: Turkiye Sigorta Birligi (TSB) kasko deger listesinden.

Kaynak: www.tsb.org.tr › Kasko Deger Listesi (aylik Excel; sutunlar: Marka Kodu, Tip Kodu, Marka Adi, Tip Adi,
yillara gore deger). Yalniz marka ve model ADLARI alinir; kasko degeri (fiyat) hicbir yere yazilmaz
(Anayasa 17.1). Tip adindan model, ilk kelime(ler)den cikarilir (ör. 'EGEA SEDAN 1.6 ...' -> 'Egea');
ayristirma ayarlari db/seed/rules/tsb_otomobil.json icindedir. Cikarim kurala dayandigi icin paket
'resmi' isaretlenmez: kayitlar onerilen olarak yuklenir, katalog yoneticisi /yonetim › Veri tohumlari'ndan acar.

Kullanim (depo kokunden; openpyxl gerekir: pip install '.[etl]'):
    python -m app.seeds.tsb 202612R1.xlsx                 # dosya elde varsa
    python -m app.seeds.tsb --latest                      # TSB sitesindeki son listeyi indirir
Cikti: db/seed/sources/tsb_otomobil.json (049_seeds.sql yukler).
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

from app.seeds import label, option, rules, write

SITE = "https://www.tsb.org.tr"
LATEST = SITE + "/InsuranceData/GetLatestExcelFile"
PAGE = SITE + "/tr/kasko-deger-listesi"
UA = "n3-seed-builder/1.0"
_SPEC = re.compile(r"^\(?\d+([.,]\d+)?\)?$")      # 1.4, 120, (155): motor/guc, model degil


def fetch_latest(dest: Path) -> tuple[Path, str]:
    req = urllib.request.Request(LATEST, headers={"User-Agent": UA, "X-Requested-With": "XMLHttpRequest"})
    with urllib.request.urlopen(req, timeout=60) as r:
        info = json.load(r)
    path = (info or {}).get("Result")
    if not path or not str(path).startswith("/content/"):
        raise SystemExit(f"TSB son liste bulunamadi: {info}")
    url = SITE + path
    out = dest / Path(path).name
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=300) as r:
        out.write_bytes(r.read())
    return out, url


def read_rows(path: Path) -> tuple[str, list[tuple[str, str]]]:
    """(sayfadaki donem, [(marka adi, tip adi)]). Baslik satiri 'Marka Adi' ve 'Tip Adi' sutunlarini tasimali."""
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    period, head, out = "", None, []
    for row in ws.iter_rows(values_only=True):
        cells = [str(c).strip() if c is not None else "" for c in row]
        if head is None:
            if "Marka Adı" in cells and "Tip Adı" in cells:
                head = (cells.index("Marka Adı"), cells.index("Tip Adı"))
            elif cells and cells[0] and not period:
                period = cells[0]
            continue
        b, t = cells[head[0]], cells[head[1]]
        if b and t:
            out.append((" ".join(b.split()), " ".join(t.split())))
    if head is None or not out:
        raise SystemExit("TSB dosyasinda 'Marka Adı' / 'Tip Adı' sutunlari bulunamadi")
    return period, out


def model_of(tip: str, cfg: dict) -> str | None:
    """Tip adindan model adi: ilk anlamli kelime (gerekirse sonrakiyle birlikte)."""
    ws = tip.split()
    while ws and ws[0] in cfg["skip"]:
        ws = ws[1:]
    if not ws or _SPEC.match(ws[0]) and "." in ws[0]:
        return None
    first = ws[0]
    if first in cfg["join"] and len(ws) > 1 and not _SPEC.match(ws[1]):
        first = first + ("" if first.endswith(".") else " ") + ws[1]
    elif "." in first.rstrip(".") or first.endswith("."):
        return None                                  # T., TRAN.ICA3 gibi kisaltma kodlari
    if cfg.get("letter_series") and len(first) == 1 and first.isalpha():
        return f"{first.upper()} Serisi"
    return first


def build(rows: list[tuple[str, str]], cfg: dict) -> tuple[list[dict], dict]:
    excl_b = set(cfg["exclude_brands"])
    excl_w = [w for w in cfg["exclude_words"]]
    keep = set(cfg["keep"])
    t, (bf, bl), (mf, ml) = cfg["type"], cfg["brand_field"], cfg["model_field"]
    counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    skipped = collections.Counter()
    for brand_raw, tip in rows:
        if brand_raw in excl_b:
            skipped["marka"] += 1
            continue
        words = f" {tip.upper()} "
        if any(f" {w} " in words for w in excl_w):
            skipped["kelime"] += 1
            continue
        alias = cfg["brand_alias"].get(brand_raw, {})
        brand = alias.get("brand") or label(brand_raw, keep)
        m = model_of(tip, cfg)
        if alias.get("model_prefix"):
            m = alias["model_prefix"] + ("" if m is None else " " + label(m, keep))
        elif m is None:
            skipped["model"] += 1
            continue
        else:
            m = label(m, keep)
        counts[brand][m] += 1
    recs: list[dict] = []
    seen: set[str] = set()
    brands = sorted(counts, key=lambda b: (-sum(counts[b].values()), b))
    for bi, b in enumerate(brands, 1):
        rb = option(t, bf, bl, b, rank=bi)
        if not rb:
            continue
        recs.append(rb)
        models = [(m, n) for m, n in counts[b].most_common() if n >= cfg.get("min_variants", 1)]
        for mi, (m, _) in enumerate(sorted(models, key=lambda x: (-x[1], x[0])), 1):
            rm = option(t, mf, ml, m, under=(bf, rb["k"]), rank=mi)
            if rm and rm["k"] != rb["k"] and rm["key"] not in seen:   # ayni katlanan ad bir kez (C-Elysee / C Elysee)
                seen.add(rm["key"])
                recs.append(rm)
    return recs, {"brands": len(brands), "rows": len(rows), "skipped": dict(skipped)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("xlsx", nargs="?", type=Path)
    ap.add_argument("--latest", action="store_true", help="TSB sitesinden son listeyi indir")
    a = ap.parse_args(argv)
    cfg = rules("tsb_otomobil")
    url = PAGE
    if a.latest:
        a.xlsx, url = fetch_latest(Path(tempfile.mkdtemp()))
    if not a.xlsx:
        ap.error("Excel dosyasi ya da --latest")
    period, rows = read_rows(a.xlsx)
    recs, st = build(rows, cfg)
    m = re.match(r"^(\d{4})(\d{2})", a.xlsx.name)
    version = f"{m.group(1)}.{m.group(2)}" if m else (period or "bilinmiyor")
    source = {
        "key": "tsb_otomobil",
        "label": "Otomobil marka ve modelleri",
        "publisher": "Türkiye Sigorta Birliği (TSB)",
        "title": f"Kasko Değer Listesi ({period})" if period else "Kasko Değer Listesi",
        "version": version,
        "url": PAGE,
        "license": "Herkese açık liste; yalnız marka ve model adları (olgu) alınır, kasko değeri (fiyat) alınmaz ve saklanmaz.",
        "attribution": "Kaynak: Türkiye Sigorta Birliği kasko değer listesi",
        "official": False,
        "use": "Otomobil işlerinde kartta ve işletme sayfası kalem formunda marka ve model seçeneği önermek.",
        "retention": "Liste yenilenince paket yeniden üretilir; listeden düşen model arşivlenir. Fiyat hiç saklanmaz.",
        "stored": "marka adı, model adı, listedeki çeşit sayısına göre sıra",
    }
    note = ("Otomobil marka/model secenekleri (049 veri tohumu). app/seeds/tsb.py ile uretilir, elle duzenlemeyin; "
            "ayristirma ayarlari db/seed/rules/tsb_otomobil.json. Model adi tip adindan kuralla cikarildigi icin "
            "kayitlar onerilen yuklenir, yonetici acar. rank: markada listedeki cesit sayisina gore sira.")
    out = write(source, recs, note)
    print(f"{out}: {sum(r['field'] == cfg['brand_field'][0] for r in recs)} marka, "
          f"{sum(r['field'] == cfg['model_field'][0] for r in recs)} model; {st} ({url})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
