"""Overture Maps Places -> CSV (sonra db/places/load_overture.sql ile core.nodes'a).

Iki adim, cunku veritabanina yazma suskun kullaniciyla (postgres) yapilir; bu betik
veritabanina hic baglanmaz, yalniz Overture'un acik S3 kovasindan okur:

  pip install -e '.[etl]'
  python -m app.places.etl --il Samsun --csv /tmp/overture_places.csv      # yalniz Samsun
  python -m app.places.etl --csv /tmp/overture_places.csv                  # tum Turkiye
  sudo -u postgres psql -p 5436 -d n3_dev -v csv=/tmp/overture_places.csv -f db/places/load_overture.sql

Secim kurallari:
- Ulke TR, kategori `app.places.trades` tablosunda (esnaf/hizmet kategorileri), kapali olmayan,
  Overture guveni >= --min-confidence (varsayilan 0.2; dusuk guvenli kayitlar aramada sona kalir).
- Il: posta kodunun ilk iki hanesi (plaka), yoksa 'TR-55' bolge kodu, yoksa yerlesim adi.
  Ilce: Overture `locality` (il adiyla ayniysa bos).
- Gorunmez/yon degistiren Unicode iceren adlar atlanir (dis icerik veridir, talimat degildir).
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import re
import sys
import time
import uuid

from app.places.tr import IL_BY_FOLD, fold, il_from, is_mobile, phone_e164, tr_title
from app.places.trades import all_categories

BUCKET = "overturemaps-us-west-2"
REGION = "us-west-2"
TURKEY_BBOX = (25.6, 35.8, 44.9, 42.2)  # xmin, ymin, xmax, ymax
COLUMNS = ["id", "names", "taxonomy", "basic_category", "confidence", "phones", "websites", "addresses",
           "bbox", "operating_status", "sources"]
CSV_FIELDS = ["source_ref", "name", "city", "district", "lon", "lat", "confidence", "attributes"]
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_CLOSED = {"permanently_closed", "temporarily_closed", "closed"}


def _s3():
    import pyarrow.fs as pafs
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    kw = {"proxy_options": proxy} if proxy else {}
    return pafs.S3FileSystem(anonymous=True, region=REGION, **kw)


def latest_release(fs) -> str:
    import pyarrow.fs as pafs
    infos = fs.get_file_info(pafs.FileSelector(f"{BUCKET}/release/"))
    names = sorted(i.base_name for i in infos if i.type == pafs.FileType.Directory)
    if not names:
        raise SystemExit("Overture surumu bulunamadi")
    return names[-1]


def transform(r: dict, *, release: str, run: str, min_conf: float, stats: collections.Counter) -> dict | None:
    """Overture satiri -> CSV satiri (ya da None: atlandi; sebebi stats'a yazilir)."""
    tax = r.get("taxonomy") or {}
    cats = [c for c in [tax.get("primary"), *(tax.get("alternates") or [])] if c]
    if not cats or not (set(cats) & all_categories()):
        stats["kategori_disi"] += 1
        return None
    addrs = r.get("addresses") or []
    a = addrs[0] if addrs else {}
    if (a.get("country") or "").upper() != "TR":
        stats["ulke_tr_degil"] += 1
        return None
    if (r.get("operating_status") or "").lower() in _CLOSED:
        stats["kapali"] += 1
        return None
    conf = float(r.get("confidence") or 0)
    if conf < min_conf:
        stats["dusuk_guven"] += 1
        return None
    name = " ".join(((r.get("names") or {}).get("primary") or "").split())[:300]
    if not name or _HIDDEN.search(name):
        stats["ad_gecersiz"] += 1
        return None
    city = il_from(a.get("postcode"), a.get("region"), None) or next(
        (IL_BY_FOLD[w] for w in fold(a.get("locality")).split() if w in IL_BY_FOLD), None)
    loc = _district_text(a.get("locality"), city)
    if not city and not loc:
        stats["il_yok"] += 1
        return None
    bb = r.get("bbox") or {}
    if bb.get("xmin") is None or bb.get("ymin") is None:
        stats["konum_yok"] += 1
        return None
    phones = [p for p in (phone_e164(x) for x in (r.get("phones") or [])) if p]
    phone = next((p for p in phones if is_mobile(p)), phones[0] if phones else None)
    srcs = r.get("sources") or []
    attrs = {
        "category": tax.get("primary"),
        "categories": cats[:12],
        "basic_category": r.get("basic_category"),
        "phone": phone,
        "phone_mobile": is_mobile(phone),
        "address": " ".join((a.get("freeform") or "").split())[:200] or None,
        "postcode": (a.get("postcode") or None),
        "website": ((r.get("websites") or [None])[0] or None),
        "licenses": sorted({s.get("license") for s in srcs if s.get("license")}),
        "datasets": sorted({s.get("dataset") for s in srcs if s.get("dataset")}),
        "release": release,
        "run": run,
    }
    if attrs["website"]:
        attrs["website"] = attrs["website"][:200]
    return {
        "source_ref": str(r["id"])[:200], "name": name, "city": city or "", "district": loc,
        "lon": f"{(bb['xmin'] + bb.get('xmax', bb['xmin'])) / 2:.7f}",
        "lat": f"{(bb['ymin'] + bb.get('ymax', bb['ymin'])) / 2:.7f}",
        "confidence": f"{conf:.4f}",
        "attributes": json.dumps({k: v for k, v in attrs.items() if v not in (None, [], "")}, ensure_ascii=False),
    }


def _district_text(locality: str | None, city: str | None) -> str:
    """'Terme, Samsun' / 'Samsun/atakum' / 'SAMSUN' -> 'Terme' / 'Atakum' / ''."""
    parts = [p for p in re.split(r"[,/\\-]+|\s{2,}", locality or "") if p.strip()]
    keep = []
    for p in parts:
        for w in p.split():
            if fold(w) in IL_BY_FOLD or (city and fold(w) == fold(city)) or fold(w) == "merkez":
                p = p.replace(w, " ")
        if p.strip():
            keep.append(p)
    return tr_title(" ".join(" ".join(keep).split()))[:80]


def finalize(rows: list[dict], cities: set[str] | None, stats: collections.Counter, min_district: int = 3,
             min_votes: int = 5) -> list[dict]:
    """Ikinci gecis: ilce adindan il bulma ve ilce yazimlarini birlestirme.
    - Ili olmayan satir: ayni ilce adi baska satirlarda tek bir ilde (%85+) geciyorsa o il.
    - Ilce yazimi: ayni (il, katlanmis ad) icin en sik yazim ('Ilkadim' -> 'İlkadım').
    - Bir ilde --min-district'ten az isletmesi olan 'ilce' (mahalle, yazim hatasi) bos birakilir."""
    loc_city: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in rows:
        if r["city"] and r["district"]:
            loc_city[fold(r["district"])][r["city"]] += 1
    for r in rows:
        if not r["city"] and r["district"]:
            c = loc_city.get(fold(r["district"]))
            if c:
                best, n = c.most_common(1)[0]
                if n >= min_votes and n / sum(c.values()) >= 0.85:
                    r["city"] = best
    spell: dict[tuple, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in rows:
        if r["city"] and r["district"]:
            spell[(r["city"], fold(r["district"]))][r["district"]] += 1
    out = []
    for r in rows:
        if not r["city"]:
            stats["il_yok"] += 1
            continue
        if cities and r["city"] not in cities:
            stats["il_secili_degil"] += 1
            continue
        if r["district"]:
            c = spell[(r["city"], fold(r["district"]))]
            r["district"] = c.most_common(1)[0][0] if sum(c.values()) >= min_district else ""
        a = json.loads(r["attributes"])
        stats["alindi"] += 1
        stats["telefonlu"] += bool(a.get("phone"))
        stats["cep_telefonlu"] += bool(a.get("phone_mobile"))
        out.append(r)
    return out


def _batches(args, release: str):
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    if args.input:
        d = ds.dataset(args.input, format="parquet")
    else:
        d = ds.dataset(f"{BUCKET}/release/{release}/theme=places/type=place/", filesystem=_s3(), format="parquet")
    x0, y0, x1, y1 = TURKEY_BBOX
    bx, by = pc.field("bbox", "xmin"), pc.field("bbox", "ymin")
    flt = (bx >= x0) & (bx <= x1) & (by >= y0) & (by <= y1)
    cols = [c for c in COLUMNS if c in d.schema.names]
    cats = pa.array(sorted(all_categories()))
    # Az bellek: dosyalar sirayla okunur; kategori disi satirlar Python'a hic gelmez.
    for b in d.to_batches(filter=flt, columns=cols, batch_size=20_000, batch_readahead=1, fragment_readahead=1):
        tax = b.column("taxonomy")
        keep = pc.or_kleene(pc.is_in(pc.struct_field(tax, "primary"), value_set=cats),
                            pc.invert(pc.is_null(pc.struct_field(tax, "alternates"))))
        yield b.num_rows, b.filter(pc.fill_null(keep, False))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.places.etl", description=__doc__.split("\n")[0])
    ap.add_argument("--csv", required=True, help="cikti CSV dosyasi")
    ap.add_argument("--il", action="append", default=[], help="yalniz bu il(ler); tekrarlanabilir: --il Samsun --il Ordu")
    ap.add_argument("--release", help="Overture surumu (varsayilan: en yenisi, orn. 2026-12-16.0)")
    ap.add_argument("--input", help="S3 yerine yerel parquet dosyasi/klasoru (deneme icin)")
    ap.add_argument("--min-confidence", type=float, default=0.2)
    ap.add_argument("--seed-catalog", action="store_true",
                    help="is turlerini veritabani yerine tohum dosyasindan al (db/seed/catalog.json)")
    args = ap.parse_args(argv)

    if not args.seed_catalog:  # onaylanan yeni is turlerinin kategorileri de aktarilsin
        from app.catalog import refresh_sync
        from app.config import get_settings
        try:
            src = refresh_sync(get_settings().database_url).source
        except Exception as e:  # noqa: BLE001  ayar yoksa tohumla devam
            src = f"seed ({e.__class__.__name__})"
        print(f"Katalog: {src}, {len(all_categories())} kategori", file=sys.stderr)

    cities = None
    if args.il:
        cities = set()
        for il in args.il:
            c = IL_BY_FOLD.get(fold(il))
            if not c:
                ap.error(f"bilinmeyen il: {il}")
            cities.add(c)

    release = args.release or ("yerel" if args.input else latest_release(_s3()))
    run = f"{release}:{uuid.uuid4().hex[:8]}"
    stats: collections.Counter = collections.Counter()
    by_city: collections.Counter = collections.Counter()
    seen: set[str] = set()
    rows: list[dict] = []
    t0 = time.time()
    print(f"Overture surumu: {release}  il: {', '.join(sorted(cities)) if cities else 'tum Turkiye'}", file=sys.stderr)
    with open(args.csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for n, b in _batches(args, release):
            stats["okundu"] += n
            stats["kategori_disi"] += n - b.num_rows
            for r in b.to_pylist():
                row = transform(r, release=release, run=run, min_conf=args.min_confidence, stats=stats)
                if row and row["source_ref"] not in seen:
                    seen.add(row["source_ref"])
                    rows.append(row)
        rows = finalize(rows, cities, stats)
        for row in rows:
            by_city[row["city"]] += 1
            w.writerow(row)
    print(f"{time.time() - t0:.0f} sn. " + ", ".join(f"{k}={v}" for k, v in stats.most_common()), file=sys.stderr)
    print("En cok: " + ", ".join(f"{c} {n}" for c, n in by_city.most_common(10)), file=sys.stderr)
    print(f"CSV: {args.csv} ({len(rows)} isletme)", file=sys.stderr)
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
