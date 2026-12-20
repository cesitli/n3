"""Cep telefonu marka tohumu: Wikidata'dan (CC0).

Akilli telefon modellerinin markasi (P1716) ya da ureticisi (P176) sayilir; ayni markanin farkli yazimlari
db/seed/rules/wikidata_telefon.json icindeki alias ile birlesir. En az min_models modeli olan markalar,
yeni model sayisina gore sirayla 'marka' secenegi olur. Modeller alinmaz (Wikidata'da yeni modeller eksik);
model secenekleri kullanimla buyur (010). Topluluk verisi oldugu icin paket resmi degildir: kayitlar onerilen
yuklenir, katalog yoneticisi /yonetim › Veri tohumlari'ndan acar.

Kullanim (depo kokunden; internet gerekir):
    python -m app.seeds.wikidata
Cikti: db/seed/sources/wikidata_telefon.json (049_seeds.sql yukler).
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from app.seeds import option, rules, write

ENDPOINT = "https://query.wikidata.org/sparql"
UA = "n3-seed-builder/1.0 (veri tohumu; https://cesitliilanlar.com)"
_QID = re.compile(r"^Q\d+$")


def run_query(q: str) -> list[dict]:
    url = ENDPOINT + "?" + urllib.parse.urlencode({"query": q, "format": "json"})
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/sparql-results+json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.load(r)["results"]["bindings"]
        except urllib.error.HTTPError as e:   # 429: Wikidata hiz siniri; bekleyip yeniden dene
            if e.code != 429 or attempt == 3:
                raise
            time.sleep(int(e.headers.get("Retry-After") or 60))
    return []


def brands(rows: list[dict], cfg: dict) -> list[tuple[str, int]]:
    """[(marka, model sayisi)]. Modelin markasi once P1716, yoksa P176. Sira: yeni modeli cok olan once
    (Wikidata kimligi recent_qid'den buyuk = yakin zamanda eklenmis kayit; eski, piyasadan cekilmis markalar
    asagi iner), esitlikte toplam model sayisi."""
    alias, drop, recent = cfg["alias"], set(cfg["drop"]), int(cfg.get("recent_qid", 0))
    per: dict[str, set[str]] = collections.defaultdict(set)
    new: collections.Counter = collections.Counter()
    for r in rows:
        m = r.get("m", {}).get("value", "").rsplit("/", 1)[-1]
        names = [r.get(k, {}).get("value", "") for k in ("brLabel", "mfLabel")]
        name = next((n for n in names if n and not _QID.match(n)), "")   # etiketi olmayan Q-kimligi sayilmaz
        name = alias.get(name, name).strip()
        if not _QID.match(m) or not name or name in drop or m in per[name]:
            continue
        per[name].add(m)
        if recent and int(m[1:]) > recent:
            new[name] += 1
    out = [(b, len(ms)) for b, ms in per.items() if len(ms) >= cfg.get("min_models", 1)]
    return sorted(out, key=lambda x: (-new[x[0]], -x[1], x[0]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rules", default="wikidata_telefon")
    a = ap.parse_args(argv)
    cfg = rules(a.rules)
    found = brands(run_query(cfg["query"]), cfg)
    t, (bf, bl) = cfg["type"], cfg["brand_field"]
    recs = [r for i, (b, _) in enumerate(found, 1) if (r := option(t, bf, bl, b, rank=i))]
    source = {
        "key": a.rules,
        "label": "Cep telefonu markaları",
        "publisher": "Wikidata (Wikimedia Vakfı)",
        "title": "Akıllı telefon modellerinin markası ve üreticisi (P1716, P176)",
        "version": dt.date.today().strftime("%Y.%m.%d"),
        "url": "https://query.wikidata.org/",
        "terms_url": "https://www.wikidata.org/wiki/Wikidata:Licensing",
        "license": "CC0 1.0 (Wikidata yapısal verisi); atıf gerekmez, yine de kaynak gösterilir.",
        "attribution": "Kaynak: Wikidata",
        "official": False,
        "use": "Cep telefonu işlerinde kartta ve işletme sayfası kalem formunda marka seçeneği önermek.",
        "retention": "Sorgu yeniden çalıştırılınca paket yenilenir; listeden düşen marka arşivlenir.",
        "stored": "marka adı, Wikidata'daki yeni model sayısına göre sıra",
    }
    note = ("Cep telefonu markalari (049 veri tohumu). app/seeds/wikidata.py ile uretilir, elle duzenlemeyin; "
            "ayarlar db/seed/rules/wikidata_telefon.json. Topluluk verisi: onerilen yuklenir, yonetici acar.")
    out = write(source, recs, note)
    print(f"{out}: {len(recs)} marka: {', '.join(b for b, _ in found[:30])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
