"""Overture Maps Divisions -> il / ilce / mahalle listesi (app/places/data/tr_areas.json.gz).

Konum seciciler (kart, "Konumu degistir", randevu sayfasi) yalniz isletme bulunan ilceleri degil,
Turkiye'nin tum il, ilce ve mahallelerini gostersin; "Konumumu bul" da tarayicinin verdigi noktayi
en yakin mahalleye cevirsin diye. Veritabanina baglanmaz; cikti depoya eklenir ve uygulama acilista okur.

  pip install -e '.[etl]'
  python -m app.places.areas_etl                      # en yeni Overture surumu
  python -m app.places.areas_etl --release 2026-12-16.0

Kaynak: Overture `divisions` temasi (OpenStreetMap, ODbL-1.0; birkac kayit Esri Community Maps, CC-BY-4.0).
Secim: region = il, county = ilce; ilcenin altindaki neighborhood / macrohood (mahalle), locality village /
town (koy, belde). Mezra (hamlet), microhood ve ilce merkezinin kendisi alinmaz. "X Mahallesi" ile "X"
ayni kayittir (tekillesir).
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import struct
import sys
from pathlib import Path

from app.places.tr import IL_BY_FOLD, fold, tr_title

OUT = Path(__file__).with_name("data") / "tr_areas.json.gz"
COLUMNS = ["id", "subtype", "class", "names", "country", "hierarchies", "geometry"]
_SUFFIX = re.compile(r"\s+(mahallesi|mahalesi|mah\.?|mh\.?)$", re.IGNORECASE)
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
NEIGHBORHOOD = {"neighborhood", "macrohood"}
SETTLEMENT = {"village": "k", "town": "b"}  # koy, belde


def point(wkb: bytes | None) -> tuple[float, float] | None:
    """WKB Point -> (lat, lon), 5 hane (~1 m)."""
    if not wkb or len(wkb) < 21:
        return None
    order = "<" if wkb[0] == 1 else ">"
    (typ,) = struct.unpack(order + "I", wkb[1:5])
    if typ % 1000 != 1:
        return None
    x, y = struct.unpack(order + "dd", wkb[5:21])
    return round(y, 5), round(x, 5)


def clean(name: str | None) -> str | None:
    n = " ".join((name or "").split())
    if not n or len(n) > 80 or _HIDDEN.search(n):
        return None
    return _SUFFIX.sub("", n).strip() or None


def build(rows: list[dict]) -> dict:
    """Overture satirlari -> {il: {ilce: {"c": [lat, lon], "m": [[ad, lat, lon, tur], ...]}}}.
    tur: "m" mahalle, "k" koy, "b" belde."""
    out: dict[str, dict[str, dict]] = {}
    counties: dict[str, tuple[str, str]] = {}
    for r in rows:
        if r.get("subtype") != "county":
            continue
        h = (r.get("hierarchies") or [[]])[0]
        il = next((IL_BY_FOLD.get(fold(x.get("name"))) for x in h if x.get("subtype") == "region"), None)
        ilce = clean((r.get("names") or {}).get("primary"))
        if not il or not ilce:
            continue
        ilce = tr_title(ilce) if ilce.isupper() else ilce
        counties[r["id"]] = (il, ilce)
        out.setdefault(il, {}).setdefault(ilce, {"c": point(r.get("geometry")), "m": []})
    seen: dict[tuple[str, str], set[str]] = {}
    for r in rows:
        sub, cls = r.get("subtype"), r.get("class")
        kind = "m" if sub in NEIGHBORHOOD else SETTLEMENT.get(cls) if sub == "locality" else None
        if not kind:
            continue
        h = (r.get("hierarchies") or [[]])[0]
        cid = next((x.get("division_id") for x in h if x.get("subtype") == "county"), None)
        if cid not in counties:
            continue
        il, ilce = counties[cid]
        name = clean((r.get("names") or {}).get("primary"))
        pt = point(r.get("geometry"))
        if not name or not pt or fold(name) == fold(ilce):
            continue
        key = fold(name)
        s = seen.setdefault((il, ilce), set())
        if key in s:
            continue
        s.add(key)
        out[il][ilce]["m"].append([name, pt[0], pt[1], kind])
    for il in out.values():
        for d in il.values():
            d["m"].sort(key=lambda m: (m[3] != "m", fold(m[0])))
    return {il: dict(sorted(v.items(), key=lambda kv: fold(kv[0]))) for il, v in sorted(out.items(), key=lambda kv: fold(kv[0]))}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--release", help="Overture surumu (varsayilan: en yenisi)")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)

    import pyarrow.compute as pc
    import pyarrow.dataset as ds

    from app.places.etl import BUCKET, _s3, latest_release

    fs = _s3()
    release = a.release or latest_release(fs)
    print(f"Overture {release} divisions okunuyor...", file=sys.stderr)
    d = ds.dataset(f"{BUCKET}/release/{release}/theme=divisions/type=division/", filesystem=fs, format="parquet")
    rows = d.to_table(columns=COLUMNS, filter=pc.field("country") == "TR").to_pylist()
    data = build(rows)
    doc = {"v": 1, "release": release,
           "source": "Overture Maps Foundation divisions (OpenStreetMap katkıcıları, ODbL-1.0)",
           "il": data}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(a.out, "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    n_ilce = sum(len(v) for v in data.values())
    n_m = sum(len(d["m"]) for v in data.values() for d in v.values())
    print(f"{len(data)} il, {n_ilce} ilçe, {n_m} mahalle/köy -> {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
