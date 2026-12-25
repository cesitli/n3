"""TUIK siniflamalari -> db/seed/sources/tuik_*.json (049 tohum paketleri).

Kaynak: TUIK Siniflama Sunucusu (siniflama.tuik.gov.tr). Sunucunun kendi sayfasinin kullandigi satir listesi tek
istekte butun surumu verir: kod, ust kod, duzey, Turkce ve Ingilizce ad. Resmi Turkce listeler oldugu icin kayitlar
acik yuklenir.

- Urun siniflamasi CPA -> tuik_cpa.json, kind='product_class' (model yeni urun turunu buna baglar; 050).
  Ayarlar db/seed/rules/tuik_cpa.json. Ad 120 karakteri asarsa kisaltilir, tamami description'da.
- Diger butun siniflamalar (faaliyet NACE, meslek ISCO, egitim ISCED, saglik ICD, dis ticaret GTIP, amac COICOP,
  bolge IBBS, kamu sektoru...) -> tuik_<sema>.json, kind='classification'. Hangi listelerin alindigi ve her
  birinin sema adi db/seed/rules/tuik_siniflamalar.json'dadir (her siniflamanin en guncel surumu); yeni liste ya
  da yeni surum yalniz o dosyaya yazilir, kod degismez.

  python -m app.seeds.tuik                    # CPA (ayarlardaki surum)
  python -m app.seeds.tuik --surum 924        # CPA'nin baska surumu (924 = CPA 2.1)
  python -m app.seeds.tuik satirlar.json      # CPA, kaydedilmis satir listesinden
  python -m app.seeds.tuik --hepsi            # tuik_siniflamalar.json'daki butun listeler
  python -m app.seeds.tuik --sema nace isco   # yalniz bu semalar
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request

from app.seeds import rules, write
from app.seeds.detsis import tr_title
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


CODE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z./_-]{0,29}$")   # 049 seed_record_check ile ayni


HIDDEN = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")   # 003 has_hidden_chars


def clean(text) -> str:
    """Gorunmez karakterler (sunucunun metinlerinde sifir genislikli bosluk var) atilir, bosluklar tekler."""
    return " ".join(HIDDEN.sub("", str(text or "")).split())


def norm_code(value) -> str:
    """'1.5.4.' -> '1.5.4'; 'BlockL4\u2011SA9' -> 'BlockL4-SA9' (sunucuda ayni kod farkli yazilabiliyor)."""
    return re.sub(r"[\u2010-\u2015\u2212]", "-", clean(value)).rstrip(".")


def build(rows: list[dict], cfg: dict) -> list[dict]:
    """Satir listesi -> kayitlar. Ustu listede olmayan (ya da kendini ust gosteren) satir once kodun kisaltilmisiyla
    (612.9 yoksa 612) baglanir, bulunamazsa (ve onun altlari) atlanir. Ayni kod tekrar ederse: duplicates='first' ilki, 'suffix' hepsi
    (01.01, 01.01-2, 01.01-3: Locarno'da bir alt sinifin urun adlari, ulke gruplarinda ayni ulkenin uyelikleri)."""
    scheme, kind = cfg["scheme"], cfg.get("kind", "product_class")
    max_level, label_max = (6, 120) if kind == "product_class" else (8, 200)
    case = tr_title if cfg.get("case") == "title" else sentence
    dups = cfg.get("duplicates", "first")
    by: dict[str, dict] = {}
    seen_keys: set[str] = set()
    for r in rows:
        code = norm_code(r.get("kod"))
        label = case(clean(r.get("tanim"))).strip()
        try:
            level = int(r.get("duzey"))
        except (TypeError, ValueError):
            continue
        if not CODE.match(code) or not label or not 1 <= level <= max_level:
            continue
        if code in by:
            if dups != "suffix":
                continue
            n = 2
            while f"{code}-{n}" in by or key_of(scheme, f"{code}-{n}") in seen_keys:
                n += 1
            code = f"{code}-{n}"
            if not CODE.match(code):
                continue
        if key_of(scheme, code) in seen_keys:      # 01.1 ile 01-1 ayni anahtara duser
            continue
        seen_keys.add(key_of(scheme, code))
        en = clean(r.get("tanim_en")) if cfg.get("label_en", True) else ""
        by[code] = {"code": code, "level": level, "label": label, "en": "" if en in ("-", label) else en,
                    "up": norm_code(r.get("ust_kod")) or None}
    for x in by.values():
        up = x["up"]
        if up and (up not in by or up == x["code"]) and x["level"] > 1:   # ICD-11'de satir kendini ust gosteriyor
            cut = up[:-1].rstrip(".-") if up == x["code"] else up
            while cut and cut not in by:
                cut = cut[:-1].rstrip(".-")
            x["up"] = cut or None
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
        rec = {"kind": kind, "key": key_of(scheme, x["code"]), "scheme": scheme, "code": x["code"],
               "level": x["level"], "label": _short(x["label"], label_max)}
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


def list_source(item: dict, meta: dict, group: str) -> dict:
    """Siniflamanin kaynak kaydi (Anayasa 14.1); ad ve sahibi TUIK'in surum listesinden."""
    short = (meta.get("Kisa_Ad") or item["scheme"]).strip()
    owner = (meta.get("Sahibi") or "").strip()
    src = {
        "key": "tuik_" + item["scheme"],
        "label": f"TÜİK: {short}"[:120],
        "publisher": "Türkiye İstatistik Kurumu (TÜİK)" + (f"; sınıflamanın sahibi: {owner}" if owner else ""),
        "title": " ".join((meta.get("Ad") or short).split())[:300],
        "url": "https://siniflama.tuik.gov.tr/",
        "license": "Kamu kurumunun herkese açık resmî istatistik sınıflaması; yalnız kod, düzey, üst kod ve adlar alınır.",
        "attribution": "Kaynak: TÜİK Sınıflama Sunucusu",
        "official": True,
        "group": group,
        "use": "Resmî sınıflama sözlüğü: tür, rol, işletme ya da kurum kaydı resmî bir koda bağlanabilsin diye adres "
               "verir; kendiliğinden hiçbir şeyi açmaz, onaylamaz.",
        "retention": "Yeni sürümde paket yeniden üretilir; sürümden düşen kod arşivlenir.",
        "stored": "Kod, düzey, üst kod, Türkçe ve (varsa) İngilizce ad",
        "version": f"{short} (TÜİK sürüm {item['surum']})",
    }
    return src


def build_lists(cfg: dict, only: list[str] | None = None, cache: str | None = None) -> list[tuple[str, int]]:
    """tuik_siniflamalar.json'daki listeleri indirir, paketleri yazar. cache: satir dosyalarinin klasoru
    (<surum>.json; varsa indirmez)."""
    items = [x for x in cfg["lists"] if not only or x["scheme"] in only]
    if only and len(items) != len(set(only)):
        raise SystemExit(f"bilinmeyen sema: {sorted(set(only) - {x['scheme'] for x in items})}")
    metas: dict[int, dict] = {}
    for tur in sorted({x["tur"] for x in items}):
        try:
            for v in json.loads(_get(cfg["catalog_url"].format(tur=tur))):
                metas[int(v.get("Id", -1))] = v
        except (OSError, ValueError):
            pass
    done = []
    for i, item in enumerate(items):
        path = f"{cache}/{item['surum']}.json" if cache else None
        try:
            with open(path, encoding="utf-8") as f:
                rows = json.load(f)
        except (TypeError, OSError):
            if i:
                time.sleep(float(cfg.get("gap_seconds", 1)))
            rows = json.loads(_get(cfg["rows_url"].format(surum=item["surum"])))
        recs = build(rows, {"kind": "classification", **item})
        if len(recs) < max(1, float(cfg["min_share"]) * len(rows)):
            raise SystemExit(f"{item['scheme']}: {len(rows)} satirdan {len(recs)} kayit cikti; bicim degismis olabilir")
        src = list_source(item, metas.get(int(item["surum"]), {}), cfg["groups"][str(item["tur"])])
        write(src, recs, f"TUIK siniflamasi {src['version']} (049 veri tohumu, kind=classification). Uretici: "
              "python -m app.seeds.tuik --hepsi (ayarlar db/seed/rules/tuik_siniflamalar.json). Elle duzenlenmez.")
        done.append((item["scheme"], len(recs)))
        print(f"tuik_{item['scheme']}: {len(recs)} kayit ({len(rows)} satir)", flush=True)
    return done


def main(argv: list[str]) -> None:
    if "--hepsi" in argv or "--sema" in argv:
        only = None
        if "--sema" in argv:
            only = []
            for a in argv[argv.index("--sema") + 1:]:
                if a.startswith("-"):
                    break
                only.append(a)
        cache = argv[argv.index("--onbellek") + 1] if "--onbellek" in argv else None
        done = build_lists(rules("tuik_siniflamalar"), only, cache)
        print(f"{len(done)} siniflama, {sum(n for _, n in done)} kayit")
        return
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
