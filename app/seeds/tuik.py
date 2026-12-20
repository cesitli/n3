"""TUIK urun siniflamasi (CPA) -> db/seed/sources/tuik_cpa.json (049 tohum paketi, kind='product_class').

Kaynak: TUIK Siniflama Sunucusu (siniflama.tuik.gov.tr), resmi Turkce CPA. Sunucunun kendi sayfasinin kullandigi
satir listesi tek istekte butun surumu verir: kod, ust kod, duzey (1 bolum .. 6 alt kategori), Turkce ve Ingilizce
ad. Resmi Turkce liste oldugu icin kayitlar acik yuklenir. Ad 120 karakteri asarsa kisaltilir, tamami
description'da. Ayarlar db/seed/rules/tuik_cpa.json (surum numarasi orada; yeni surumde degistirilir).

  python -m app.seeds.tuik                 # ayarlardaki surumu indirir
  python -m app.seeds.tuik --surum 924     # baska surum (924 = CPA 2.1)
  python -m app.seeds.tuik satirlar.json   # kaydedilmis satir listesinden
"""
from __future__ import annotations

import json
import sys
import urllib.request

from app.seeds import rules, write
from app.seeds.myk import key_of

UA = "n3-seed-builder/1.0 (veri tohumu; https://cesitliilanlar.com)"

SOURCE = {
    "key": "tuik_cpa",
    "label": "TÜİK ürün sınıflaması (CPA)",
    "publisher": "Türkiye İstatistik Kurumu (TÜİK)",
    "title": "Faaliyete Göre Ürünlerin İstatistiki Sınıflaması (CPA)",
    "url": "https://siniflama.tuik.gov.tr/",
    "license": "Kamu kurumunun herkese açık resmî istatistik sınıflaması; yalnız kod, düzey, üst kod ve adlar alınır.",
    "attribution": "Kaynak: TÜİK Sınıflama Sunucusu",
    "official": True,
    "use": "Model yeni ürün türü kurarken ürünü resmî ürün sınıflamasında bir sınıfa bağlar (adres verir, kapı "
           "değildir).",
    "retention": "Yeni sürümde paket yeniden üretilir; sürümden düşen sınıf arşivlenir, ona bağlı türler çalışır.",
    "stored": "CPA kodu, düzeyi, üst sınıfı, Türkçe ve İngilizce adı",
}

_LOWER = str.maketrans({"I": "ı", "İ": "i"})
_UPPER = str.maketrans({"i": "İ", "ı": "I"})


def sentence(text: str) -> str:
    """'TARIM, ORMANCILIK VE BALIKÇILIK ÜRÜNLERİ' -> 'Tarım, ormancılık ve balıkçılık ürünleri' (Turkce harfle);
    karisik yazilmis ad oldugu gibi, yalniz ilk harf buyuk."""
    t = " ".join(str(text or "").split())
    if t.isupper():
        t = t.translate(_LOWER).lower()
    return t[:1].translate(_UPPER).upper() + t[1:]


def _short(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0].rstrip(" ,;-(") + "…"


def build(rows: list[dict], cfg: dict) -> list[dict]:
    """Satir listesi -> kayitlar. Ustu listede olmayan satir (ve onun altlari) atlanir."""
    scheme = cfg["scheme"]
    by: dict[str, dict] = {}
    for r in rows:
        code = str(r.get("kod") or "").strip()
        label = sentence(r.get("tanim") or "")
        try:
            level = int(r.get("duzey"))
        except (TypeError, ValueError):
            continue
        if not code or not label or not 1 <= level <= 6 or code in by:
            continue
        by[code] = {"code": code, "level": level, "label": label, "en": " ".join(str(r.get("tanim_en") or "").split()),
                    "up": str(r.get("ust_kod") or "").strip() or None}
    ok: dict[str, bool] = {}

    def rooted(code: str, depth: int = 0) -> bool:
        if code not in ok:
            x = by.get(code)
            ok[code] = bool(x) and depth < 8 and ((x["level"] == 1 and not x["up"]) or
                                                  (x["level"] > 1 and bool(x["up"]) and rooted(x["up"], depth + 1)))
        return ok[code]

    out = []
    for x in by.values():
        if not rooted(x["code"]):
            continue
        rec = {"kind": "product_class", "key": key_of(scheme, x["code"]), "scheme": scheme, "code": x["code"],
               "level": x["level"], "label": _short(x["label"], 120)}
        if rec["label"] != x["label"]:
            rec["description"] = x["label"][:1000]
        if x["en"]:
            rec["label_en"] = _short(x["en"], 200)
        if x["up"]:
            rec["parent"] = key_of(scheme, x["up"])
        out.append(rec)
    return out


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json",
                                               "Accept-Language": "tr-TR,tr;q=0.9"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def download(cfg: dict, surum: int) -> tuple[list[dict], str]:
    rows = json.loads(_get(cfg["rows_url"].format(surum=surum)))
    name = str(surum)
    try:
        for v in json.loads(_get(cfg["versions_url"])):
            if int(v.get("Id", -1)) == surum:
                name = v.get("Kisa_Ad") or name
    except (OSError, ValueError):
        pass
    return rows, name


def main(argv: list[str]) -> None:
    cfg = rules("tuik_cpa")
    surum = int(cfg["surum"])
    if "--surum" in argv:
        surum = int(argv[argv.index("--surum") + 1])
    files = [a for a in argv if not a.startswith("-") and not a.isdigit()]
    if files:
        with open(files[0], encoding="utf-8") as f:
            rows, name = json.load(f), str(surum)
    else:
        rows, name = download(cfg, surum)
    recs = build(rows, cfg)
    if len(recs) < int(cfg["min_records"]):
        raise SystemExit(f"liste beklenenden kisa ({len(recs)} sinif, {len(rows)} satir); surum ya da bicim degismis olabilir")
    src = SOURCE | {"version": f"{name} (TÜİK sürüm {surum})"}
    out = write(src, recs, "TUIK urun siniflamasi (049 veri tohumu, kind=product_class). Uretici: python -m "
                "app.seeds.tuik (ayarlar db/seed/rules/tuik_cpa.json). Elle duzenlenmez.")
    levels = {lv: sum(1 for r in recs if r["level"] == lv) for lv in range(1, 7)}
    print(f"{out}: {len(recs)} sinif, duzeyler {levels}")


if __name__ == "__main__":
    main(sys.argv[1:])
