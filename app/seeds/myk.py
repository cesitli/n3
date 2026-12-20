"""MYK ulusal yeterlilikleri -> db/seed/sources/myk_yeterlilik.json (049 tohum paketi, kind='qualification').

Kaynak: Mesleki Yeterlilik Kurumu portalindaki yeterlilik arama sayfasi (resmi liste, herkese acik). Sayfa butun
onayli yeterlilikleri tek tabloda verir: kod, ad, seviye, sektor. Belge zorunlulugu (5544 s. Kanun ek-1 ya da
diger mevzuat) ve tehlikeli is isareti ayni sayfanin kendi suzgecleriyle alinir; platform siniflandirmaz.
Ayarlar db/seed/rules/myk_yeterlilik.json icindedir.

  python -m app.seeds.myk            # portaldan indirir (dort istek, aralarda bekler)
  python -m app.seeds.myk sayfa.html # kaydedilmis liste sayfasindan (isaretler bos kalir)
"""
from __future__ import annotations

import html
import re
import sys
import time
import urllib.parse
import urllib.request

from app.seeds import rules, write

UA = "n3-seed-builder/1.0 (veri tohumu; https://cesitliilanlar.com)"

SOURCE = {
    "key": "myk_yeterlilik",
    "label": "MYK ulusal yeterlilikleri",
    "publisher": "Mesleki Yeterlilik Kurumu (MYK)",
    "title": "Ulusal Yeterlilikler",
    "url": "https://portal.myk.gov.tr/index.php?option=com_yeterlilik&view=arama",
    "license": "Kamu kurumunun herkese açık resmî listesi; yalnız yeterlilik kodu, adı, seviyesi, sektörü ve belge "
               "zorunluluğu alınır (kişisel ya da belge sahibi verisi yok).",
    "attribution": "Kaynak: Mesleki Yeterlilik Kurumu",
    "official": True,
    "use": "Kişinin rolünde sahip olduğu MYK belgesini resmî listeden seçmesi (beyan); belgenin zorunlu olduğu "
           "işlerde bunu göstermek.",
    "retention": "Liste yenilenince paket yeniden üretilir; listeden düşen yeterlilik arşivlenir, onu seçmiş "
                 "rollerde görünmez olur.",
    "stored": "yeterlilik kodu, adı, seviyesi, sektörü, belge zorunluluğu dayanağı, tehlikeli iş işareti",
}


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def parse(page: str) -> dict[str, dict]:
    """Liste sayfasi -> {kod: {label, level, sector}}. Bir yeterlilik revizyon sayisi kadar satir tutar; ilki yeter."""
    out: dict[str, dict] = {}
    for piece in re.split(r"(?=<tr\b[^>]*data-yet-group=)", page)[1:]:
        code = re.match(r'<tr\b[^>]*data-yet-group="([^"]+)"', piece).group(1).strip()
        if code in out:
            continue
        name = re.search(r'<td class="myk-uy-ad"[^>]*>(.*?)</td>', piece, re.DOTALL)
        if not name:
            continue
        level = re.search(r'myk-tag[^"]*">\s*(\d+)', piece)
        sector = re.search(r'<td class="myk-uy-sektor"[^>]*>(.*?)</td>', piece, re.DOTALL)
        out[code] = {"label": _clean(name.group(1)), "level": int(level.group(1)) if level else None,
                     "sector": _clean(sector.group(1)) if sector else None}
    return out


def codes(page: str) -> set[str]:
    return {c.strip() for c in re.findall(r'<tr\b[^>]*data-yet-group="([^"]+)"', page)}


def key_of(scheme: str, code: str) -> str:
    """049'daki core.seed_code_key ile ayni kural."""
    return scheme + "_" + re.sub(r"[^a-z0-9]+", "_", code.lower())


def build(items: dict[str, dict], cfg: dict, mandatory: dict[str, str] | None = None,
          hazardous: set[str] | None = None) -> list[dict]:
    mandatory, hazardous = mandatory or {}, hazardous or set()
    scheme = cfg["scheme"]
    out = []
    for code in sorted(items):
        it = items[code]
        key = key_of(scheme, code)
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", key) or not it["label"]:
            continue
        rec = {"kind": "qualification", "key": key, "scheme": scheme, "code": code, "label": it["label"][:120]}
        if it.get("level") in range(1, 9):
            rec["level"] = it["level"]
        if it.get("sector"):
            rec["sector"] = it["sector"][:80]
        if code in mandatory:
            rec["mandatory"] = mandatory[code]
        if code in hazardous:
            rec["hazardous"] = True
        out.append(rec)
    return out


def _fetch(url: str, data: dict | None = None) -> str:
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read().decode("utf-8", "replace")


def download(cfg: dict) -> tuple[dict[str, dict], dict[str, str], set[str]]:
    gap = float(cfg.get("gap_seconds", 3))
    items = parse(_fetch(cfg["url"]))
    mandatory: dict[str, str] = {}
    for field, basis in cfg["mandatory"].items():
        time.sleep(gap)
        for c in codes(_fetch(cfg["url"], cfg["form"] | {field: "1"})):
            mandatory.setdefault(c, basis)
    time.sleep(gap)
    hazardous = codes(_fetch(cfg["url"], cfg["form"] | cfg["hazardous"]))
    return items, mandatory, hazardous


def main(argv: list[str]) -> None:
    cfg = rules("myk_yeterlilik")
    if argv:
        with open(argv[0], encoding="utf-8") as f:
            items, mandatory, hazardous = parse(f.read()), {}, set()
    else:
        items, mandatory, hazardous = download(cfg)
    if len(items) < 100:
        raise SystemExit(f"liste beklenenden kisa ({len(items)}); sayfa bicimi degismis olabilir")
    recs = build(items, cfg, mandatory, hazardous)
    src = SOURCE | {"version": time.strftime("%Y.%m.%d")}
    out = write(src, recs, "MYK ulusal yeterlilikleri (049 veri tohumu, kind=qualification). Uretici: "
                "python -m app.seeds.myk (ayarlar db/seed/rules/myk_yeterlilik.json). Elle duzenlenmez.")
    print(f"{out}: {len(recs)} yeterlilik, {len(mandatory)} zorunlu, {len(hazardous)} tehlikeli")


if __name__ == "__main__":
    main(sys.argv[1:])
