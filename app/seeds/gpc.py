"""GS1 GPC urun agaci -> db/seed/sources/gpc_urun_agaci.json (049 tohum paketi, kind='product_class').

Kaynak: GS1'in herkese acik GPC Browser API'si; en guncel Ingilizce yayin (JSON) indirilir. Duzey 1-4 (segment,
aile, sinif, brick) alinir, nitelik duzeyleri (5-6) alinmaz; pasif dugumler atlanir. Turkce ad kaynakta yoktur:
db/seed/rules/gpc_tr.tsv'deki model cevirisi + gpc_urun_agaci.json'daki ek kurallari (Other, Variety Packs,
(Frozen), kesme cicek ...) kullanilir. Bu yuzden kaynak resmi sayilmaz (official=false): kayitlar 'onerilen'
yuklenir, katalog yoneticisi /yonetim > Veri tohumlari'ndan acar. Cevirisi bulunmayan ad paketi durdurur (yeni
yayinda yeni ad gelirse once gpc_tr.tsv'ye eklenir).

  python -m app.seeds.gpc            # en guncel yayini indirir
  python -m app.seeds.gpc gpc.json   # kaydedilmis yayin dosyasindan
"""
from __future__ import annotations

import json
import re
import sys
import urllib.request

from app.seeds import RULES, rules, write

UA = "n3-seed-builder/1.0 (veri tohumu; https://cesitliilanlar.com)"

SOURCE = {
    "key": "gpc_urun_agaci",
    "label": "GS1 GPC ürün ağacı",
    "publisher": "GS1 (Türkçe adlar: model önerisi)",
    "title": "Global Product Classification (GPC)",
    "url": "https://gpc-browser.gs1.org/",
    "terms_url": "https://www.gs1.org/terms-use",
    "license": "GS1 GPC, GS1'in herkese açık GPC Browser'ından ücretsiz indirilen yayındır (GS1 kullanım koşulları). "
               "Türkçe adlar GS1'in değil, platformun model çevirisidir; yönetici onayıyla açılır.",
    "attribution": "Kaynak: GS1 GPC (Türkçe adlar platform çevirisi)",
    "official": False,
    "use": "Model yeni ürün türü kurarken ürünü bu ağaçta bir sınıfa bağlar (adres verir, kapı değildir); aynı "
           "sınıftaki türler ve aramalar birbirini bulur.",
    "retention": "Yeni GPC yayınında paket yeniden üretilir; yayından düşen sınıf arşivlenir, ona bağlı türler "
                 "çalışmaya devam eder.",
    "stored": "GPC kodu, düzeyi, üst sınıfı, İngilizce özgün adı ve Türkçe ad önerisi",
}


def translations(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (RULES / name).read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            en, tr = line.split("\t", 1)
            out[en] = tr
    return out


def latin(text: str) -> str:
    """Bilimsel ad yazimi: cins buyuk, gerisi kucuk ('Brassica Oleracea var. Italica' -> 'Brassica oleracea var.
    italica'); melez isareti x -> ×, AA/AAA gibi grup kodlari ve 'M.' kisaltmalari oldugu gibi."""
    words = text.split()
    out = words[:1]
    for w in words[1:]:
        if w in ("x", "X", "×"):
            out.append("×")
        elif (w.isupper() and len(w) <= 4) or re.fullmatch(r"[A-Z]\.", w):
            out.append(w)
        else:
            out.append(w.lower())
    return " ".join(out)


class Namer:
    """Ingilizce GPC adi -> Turkce oneri (ceviri sozlugu + kurallar). Bulunamazsa None."""

    def __init__(self, cfg: dict, tr: dict[str, str]):
        self.tr = tr
        self.suffix = [(re.compile(rx), tpl) for rx, tpl in cfg["suffix"]]
        forms = cfg["plant_forms"]
        self.forms = forms
        self.plant = re.compile(r"^(.+?) - (" + "|".join(map(re.escape, forms)) + r")$")
        self.latin_segments = set(cfg["latin_segments"])
        self.latin_skip = re.compile(cfg["latin_skip"])

    def _base(self, en: str, segment: str) -> str | None:
        t = self.tr.get(en)
        if t is None:
            m = self.plant.match(en)
            if not m:
                return None
            genus, form = m.group(1).strip(), self.forms[m.group(2)]
            if genus.endswith(" Other"):
                return f"{latin(genus[:-6].strip())} (diğer, {form})"
            return f"{latin(genus)} ({form})"
        if segment in self.latin_segments and "(" not in t:
            p = re.search(r"\(([^()]+)\)\s*$", en)
            if p and p.group(1)[:1].isupper() and not self.latin_skip.search(p.group(1)):
                t = f"{t} ({latin(p.group(1).strip())})"
        return t

    def name(self, en: str, segment: str) -> str | None:
        t = self._base(en, segment)
        if t is not None:
            return t
        for rx, tpl in self.suffix:
            m = rx.match(en)
            if m and m.group(1).strip():
                b = self.name(m.group(1).strip(), segment)
                if b is None:
                    return None
                return re.sub(r"\s+-\s*\(", " (", tpl.format(b=b.rstrip(" -")))
        return None


def walk(nodes: list[dict], max_level: int, parent: dict | None = None, segment: str | None = None):
    """Yayin agaci -> (dugum, ust dugum, segment adi); pasifler ve altlari atlanir."""
    for n in nodes or []:
        level = int(n.get("Level") or 0)
        if level < 1 or level > max_level or n.get("Active") is False:
            continue
        seg = segment or n["Title"].strip()
        yield n, parent, seg
        yield from walk(n.get("Childs") or [], max_level, n, seg)


def key_of(scheme: str, code: str) -> str:
    """049'daki core.seed_code_key ile ayni kural."""
    return scheme + "_" + re.sub(r"[^a-z0-9]+", "_", code.lower())


def build(doc: dict, cfg: dict, tr: dict[str, str]) -> tuple[list[dict], list[str]]:
    """Yayin -> (kayitlar, cevirisi bulunamayan adlar)."""
    namer, scheme = Namer(cfg, tr), cfg["scheme"]
    out, missing = [], []
    for n, parent, seg in walk(doc.get("Schema") or [], int(cfg["max_level"])):
        en = re.sub(r"\s+", " ", str(n["Title"])).strip()
        code = str(n["Code"]).strip()
        label = namer.name(n["Title"].strip(), seg)
        if label is None:
            missing.append(n["Title"].strip())
            continue
        if len(label) > 120:  # once bilimsel ad duser, yine uzunsa kesilir
            label = re.sub(r" \([^()]*\)$", "", label) if label.count("(") else label
            label = label[:120].rstrip()
        rec = {"kind": "product_class", "key": key_of(scheme, code), "scheme": scheme, "code": code,
               "level": int(n["Level"]), "label": label[:1].upper() + label[1:], "label_en": en[:200]}
        if parent is not None:
            rec["parent"] = key_of(scheme, str(parent["Code"]).strip())
        out.append(rec)
    return out, missing


def _get(url: str, referer: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def download(cfg: dict) -> dict:
    pubs = json.loads(_get(cfg["publications_url"].format(language=cfg["language"]), cfg["referer"]))["result"]
    pubs = [p for p in pubs if p.get("languageId") == cfg["language"] and p.get("browser")]
    if not pubs:
        raise SystemExit("GPC yayini bulunamadi")
    pub = max(pubs, key=lambda p: p["publicationId"])
    print(f"yayin: {pub['publicationId']} {pub.get('publicationName')}")
    return json.loads(_get(cfg["download_url"].format(publication=pub["publicationId"]), cfg["referer"]))


def version(doc: dict) -> str:
    """'30/11/2026' -> 'v20261130' (yayin tarihi)."""
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", str(doc.get("DateUtc", "")).strip())
    return f"v{m.group(3)}{m.group(2)}{m.group(1)}" if m else "v0"


def main(argv: list[str]) -> None:
    cfg = rules("gpc_urun_agaci")
    if argv:
        with open(argv[0], encoding="utf-8") as f:
            doc = json.load(f)
    else:
        doc = download(cfg)
    recs, missing = build(doc, cfg, translations(cfg["translations"]))
    if missing:
        print("\n".join(sorted(set(missing))[:50]))
        raise SystemExit(f"{len(set(missing))} adin Turkcesi yok; db/seed/rules/{cfg['translations']} dosyasina ekleyin")
    if len(recs) < 1000:
        raise SystemExit(f"agac beklenenden kucuk ({len(recs)}); yayin bicimi degismis olabilir")
    src = SOURCE | {"version": version(doc)}
    out = write(src, recs, "GS1 GPC urun agaci, duzey 1-4 (049 veri tohumu, kind=product_class). Uretici: "
                "python -m app.seeds.gpc (ayarlar db/seed/rules/gpc_urun_agaci.json, ceviri gpc_tr.tsv). "
                "Elle duzenlenmez.")
    print(f"{out}: {len(recs)} sinif")


if __name__ == "__main__":
    main(sys.argv[1:])
