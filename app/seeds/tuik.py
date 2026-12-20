"""TUIK urun siniflamasi (CPA) -> db/seed/sources/tuik_cpa.json (049 tohum paketi, kind='product_class').

Kaynak: TUIK Siniflama Sunucusu (biruni.tuik.gov.tr), resmi Turkce CPA. Site yalniz Turkiye'den acilir; bu betik
sunucuda calisir. Uc yol (ayarlar db/seed/rules/tuik_cpa.json):

  python -m app.seeds.tuik cpa.xlsx      # siteden elle indirilen dosya (.xlsx, .csv ya da kaydedilmis .html)
  python -m app.seeds.tuik --indir       # surum sayfasindaki indirme baglantisini bulup okur; yoksa satir
                                         # sayfalarini araliklarla gezer (binlerce istek, yarim saat surebilir)
  python -m app.seeds.tuik --indir --surum 118

Kod bicimi kuraldan: bolum harfi (A) duzey 1, 01 duzey 2, 01.1 duzey 3, 01.11 duzey 4, 01.11.1 duzey 5,
01.11.11 duzey 6; ust sinif koddan, bolumun ustu dosyadaki sira ya da ayarlardaki araliklarla bulunur.
Resmi Turkce liste oldugu icin kayitlar acik yuklenir. Ad 120 karakteri asarsa kisaltilir, tamami description'da.
"""
from __future__ import annotations

import csv
import html
import io
import re
import sys
import time
import urllib.parse
from pathlib import Path

from app.seeds import ROOT, rules, write
from app.seeds.kesif import decode, fetch
from app.seeds.myk import key_of

SOURCE = {
    "key": "tuik_cpa",
    "label": "TÜİK ürün sınıflaması (CPA)",
    "publisher": "Türkiye İstatistik Kurumu (TÜİK)",
    "title": "Faaliyete Göre Ürün Sınıflaması (CPA)",
    "url": "https://biruni.tuik.gov.tr/DIESS/SiniflamaTurListeAction.do",
    "license": "Kamu kurumunun herkese açık resmî istatistik sınıflaması; yalnız kod, düzey ve Türkçe ad alınır.",
    "attribution": "Kaynak: TÜİK Sınıflama Sunucusu",
    "official": True,
    "use": "Model yeni ürün türü kurarken ürünü resmî ürün sınıflamasında bir sınıfa bağlar (adres verir, kapı "
           "değildir).",
    "retention": "Yeni sürümde paket yeniden üretilir; sürümden düşen sınıf arşivlenir, ona bağlı türler çalışır.",
    "stored": "CPA kodu, düzeyi, üst sınıfı ve Türkçe adı",
}

CODE = re.compile(r"^(?:[A-Z]|\d{2}(?:\.\d{1,2}){0,3})$")


def norm_code(raw: str) -> str | None:
    """'01.11.11', '011111', 'A' -> bicimli kod; CPA kodu degilse None."""
    c = re.sub(r"\s+", "", str(raw or "")).strip().rstrip(".")
    if re.fullmatch(r"[A-Z]", c):
        return c
    if re.fullmatch(r"\d{2,6}", c):    # noktasiz: 011111 -> 01.11.11, 0111 -> 01.11, 011 -> 01.1
        c = ".".join(x for x in (c[:2], c[2:4], c[4:6]) if x)
    if not CODE.match(c):
        return None
    parts = c.split(".")
    # 01.1 / 01.11 / 01.11.1 / 01.11.11: ikinci parca 1-2 hane, ucuncu 1-2 hane; baska bicim kabul edilmez
    if len(parts) >= 3 and len(parts[1]) != 2:
        return None
    if len(parts) == 4 and len(parts[2]) != 1:
        return None
    return c


def level_of(code: str) -> int:
    if code.isalpha():
        return 1
    parts = code.split(".")
    if len(parts) == 1:
        return 2
    if len(parts) == 2:
        return 3 if len(parts[1]) == 1 else 4
    return 5 if len(parts[2]) == 1 else 6


def parent_of(code: str) -> str | None:
    lv = level_of(code)
    if lv <= 2:
        return None          # bolumun ustu ayrica bulunur
    if lv in (3, 5):
        return code[:-2]     # 01.1 -> 01, 01.11.1 -> 01.11
    return code[:-1]         # 01.11 -> 01.1, 01.11.11 -> 01.11.1


def _clean(text) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(text or ""))).split())


def pairs_from_table(rows: list[list[str]]) -> list[tuple[str, str]]:
    """Tablo satirlari -> (kod, ad). Baslikta 'kod' gecen sutun kod, 'tanim/ad/aciklama' gecen sutun ad; baslik
    yoksa ilk kod gorunumlu hucre kod, ondan sonraki ilk dolu hucre ad sayilir."""
    out: list[tuple[str, str]] = []
    ci = li = None
    for row in rows:
        cells = [_clean(c) for c in row]
        low = [c.lower() for c in cells]
        if ci is None and any("kod" in c for c in low):
            ci = next(i for i, c in enumerate(low) if "kod" in c)
            li = next((i for i, c in enumerate(low) if i != ci and re.search(r"tan[ıi]m|ad[ıi]?$|a[çc][ıi]klama|isim", c)),
                      None)
            continue
        if ci is not None and li is not None and max(ci, li) < len(cells):
            code = norm_code(cells[ci])
            if code and cells[li]:
                out.append((code, cells[li]))
            continue
        for i, c in enumerate(cells):
            code = norm_code(c)
            if code:
                label = next((x for x in cells[i + 1:] if x and not norm_code(x)), "")
                if label:
                    out.append((code, label))
                break
    return out


def rows_from_html(page: str) -> list[list[str]]:
    rows = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S | re.I):
        rows.append(re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, re.S | re.I))
    return rows


def pairs_from_links(page: str, marker: str) -> list[tuple[str, str]]:
    """Satir baglantilari: <a href="...SiniflamaSatirListeAction...kod=01.11...">01.11 - Tahillar ...</a>."""
    out = []
    for href, text in re.findall(r"""<a\b[^>]*href=["']([^"']*%s[^"']*)["'][^>]*>(.*?)</a>""" % re.escape(marker),
                                 page, re.S | re.I):
        t = _clean(text)
        m = re.match(r"^([A-Z]|\d{2}(?:\.\d{1,2}){0,3}|\d{2,6})\s*[-–:.]?\s+(.+)$", t)
        if m and (code := norm_code(m.group(1))):
            out.append((code, m.group(2).strip()))
        elif (k := re.search(r"[?&;]kod=([^&]+)", html.unescape(href))) and (code := norm_code(urllib.parse.unquote(k.group(1)))) \
                and t and not norm_code(t):
            out.append((code, t))
    return out


def read_file(path: Path) -> list[tuple[str, str]]:
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    if raw[:2] == b"PK" or suffix == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        rows = [[("" if v is None else str(v)) for v in r] for ws in wb.worksheets for r in ws.iter_rows(values_only=True)]
        return pairs_from_table(rows)
    if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise SystemExit("eski Excel (.xls) okunmuyor: dosyayi Excel/LibreOffice'te .xlsx ya da .csv olarak kaydedin")
    text = decode(raw, "")
    if suffix in (".csv", ".txt") or not re.search(r"<t[dr]\b", text, re.I):
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|") if text.strip() else csv.excel
        return pairs_from_table(list(csv.reader(io.StringIO(text), dialect)))
    return pairs_from_table(rows_from_html(text)) or pairs_from_links(text, "kod=")


def build(pairs: list[tuple[str, str]], cfg: dict) -> list[dict]:
    """(kod, ad) -> kayitlar. Ilk gorulen ad kalir; ustu olmayan kod (bolumu bulunamayan) atlanir."""
    scheme = cfg["scheme"]
    names: dict[str, str] = {}
    section_of: dict[str, str] = {}
    current = None
    for code, label in pairs:
        if code in names:
            continue
        names[code] = label
        if code.isalpha():
            current = code
        elif level_of(code) == 2 and current:
            section_of[code] = current
    ranges = {s: (a, b) for s, (a, b) in cfg.get("sections", {}).items()}
    out = []
    for code, label in names.items():
        lv = level_of(code)
        parent = parent_of(code)
        if lv == 2:
            parent = section_of.get(code) or next((s for s, (a, b) in ranges.items() if a <= int(code) <= b), None)
            if parent not in names:
                parent = None
            if parent is None and any(c.isalpha() for c in names):
                continue
        if lv > 2 and parent not in names:
            continue
        label = label[:1].upper() + label[1:]
        rec = {"kind": "product_class", "key": key_of(scheme, code), "scheme": scheme, "code": code, "level": lv}
        if len(label) > 120:
            rec["label"] = label[:119].rsplit(" ", 1)[0].rstrip(" ,;-") + "…"
            rec["description"] = label[:1000]
        else:
            rec["label"] = label
        if lv == 2 and parent is None:
            rec["level"] = 1      # dosyada bolum yoksa bolumler en ust duzeydir
        elif parent:
            rec["parent"] = key_of(scheme, parent)
        out.append(rec)
    keys = {r["key"] for r in out}
    return [r for r in out if r.get("parent") is None or r["parent"] in keys]


def download(cfg: dict, surum: int) -> list[tuple[str, str]]:
    gap = float(cfg["gap_seconds"])
    start = cfg["version_url"].format(surum=surum)
    status, ctype, body = fetch(start)
    if status != 200:
        raise SystemExit(f"surum sayfasi acilmadi ({status}): {start}")
    page = decode(body, ctype)
    hint = re.compile(cfg["download_hint"])
    for href, text in re.findall(r"""<a\b[^>]*href=["']([^"'#]+)["'][^>]*>(.*?)</a>""", page, re.S | re.I):
        if hint.search(href) or hint.search(_clean(text)):
            url = urllib.parse.urljoin(start, html.unescape(href))
            time.sleep(gap)
            st, ct, data = fetch(url)
            if st == 200 and data:
                tmp = ROOT / "kesif" / "tuik_indirilen"
                tmp.parent.mkdir(exist_ok=True)
                tmp = tmp.with_suffix(".xlsx" if data[:2] == b"PK" else ".html" if b"<t" in data[:20000].lower() else ".csv")
                tmp.write_bytes(data)
                pairs = read_file(tmp)
                print(f"indirme baglantisi: {url} -> {tmp} ({len(pairs)} satir)")
                if len(pairs) >= int(cfg["min_records"]):
                    return pairs
    print("indirme baglantisi bulunamadi; satir sayfalari geziliyor")
    return crawl(cfg, start, page)


def crawl(cfg: dict, start: str, page: str) -> list[tuple[str, str]]:
    marker, gap = cfg["row_link"], float(cfg["gap_seconds"])
    pairs = pairs_from_table(rows_from_html(page)) + pairs_from_links(page, marker)
    queue = [urllib.parse.urljoin(start, html.unescape(h)) for h in
             re.findall(r"""href=["']([^"']*%s[^"']*)["']""" % re.escape(marker), page, re.I)]
    seen: set[str] = set()
    n = 0
    while queue and n < int(cfg["max_pages"]):
        url = queue.pop(0)
        sid = re.search(r"satirId=(\d+)", url)
        k = sid.group(1) if sid else url
        if k in seen:
            continue
        seen.add(k)
        time.sleep(gap)
        status, ctype, body = fetch(url)
        n += 1
        if status != 200:
            continue
        p = decode(body, ctype)
        pairs += pairs_from_table(rows_from_html(p)) + pairs_from_links(p, marker)
        queue += [urllib.parse.urljoin(url, html.unescape(h)) for h in
                  re.findall(r"""href=["']([^"']*%s[^"']*)["']""" % re.escape(marker), p, re.I)]
        if n % 100 == 0:
            print(f"{n} sayfa, {len({c for c, _ in pairs})} kod", flush=True)
    return pairs


def main(argv: list[str]) -> None:
    cfg = rules("tuik_cpa")
    surum = int(cfg["surum"])
    if "--surum" in argv:
        surum = int(argv[argv.index("--surum") + 1])
    if "--indir" in argv:
        pairs = download(cfg, surum)
    elif argv and not argv[0].startswith("-"):
        pairs = read_file(Path(argv[0]))
    else:
        raise SystemExit(__doc__)
    recs = build(pairs, cfg)
    if len(recs) < int(cfg["min_records"]):
        raise SystemExit(f"liste beklenenden kisa ({len(recs)} sinif, {len(pairs)} satir); dosya ya da sayfa bicimi "
                         "farkli olabilir: python -m app.seeds.kesif tuik ciktisini gonderin")
    src = SOURCE | {"version": f"{cfg['version_label']} (surum {surum}, {time.strftime('%Y.%m.%d')})"}
    out = write(src, recs, "TUIK urun siniflamasi (049 veri tohumu, kind=product_class). Uretici: python -m "
                "app.seeds.tuik (ayarlar db/seed/rules/tuik_cpa.json). Elle duzenlenmez.")
    levels = {lv: sum(1 for r in recs if r["level"] == lv) for lv in range(1, 7)}
    print(f"{out}: {len(recs)} sinif, duzeyler {levels}")


if __name__ == "__main__":
    main(sys.argv[1:])
