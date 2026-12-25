"""DETSIS kamu birimleri -> db/seed/sources/detsis_kurumlar.json (049 tohum paketi, kind='public_body').

Kaynak: Devlet Teskilati Merkezi Kayit Sistemi (www.detsis.gov.tr). Sitenin kendi sayfalarinin kullandigi herkese
acik servis (yetkiliapi.detsis.gov.tr/api/backoffice/unauthorizedaccessdata/...) okunur; giris, form, kisisel veri
yok. Site yalniz Turkiye'den acilir; bu betik sunucuda calisir. Ayarlar db/seed/rules/detsis_kurumlar.json.

Agac ust menuden (birimler/topmenu) baslar, her birimin alt birimleri sayfa sayfa alinir. Butun teskilat (her
okul, her sube) yuz binlercedir; varsayilan olarak yalniz "ana kurum" isaretli birimler ve en cok max_depth duzey
alinir. DETSIS numarasi liste satirinda yoksa birimin kunye kaydindan (birimler?birimId=) alinir.

  python -m app.seeds.detsis             # indirir, paketi yazar
  python -m app.seeds.detsis --deneme    # yalniz ilk birkac istegi yapar, ham cevaplari kesif/detsis_ham/'a yazar
  python -m app.seeds.detsis --dosya detsis_ham.json   # servise gitmez, tarayicida toplanan cevaplardan uretir

Servis yurt disi sunuculardan acilmaz (baglanti zaman asimina ugrar). O zaman app/seeds/detsis_tarayici.js
www.detsis.gov.tr sayfasinda tarayici konsoluna yapistirilir; ayni gezintiyi yapip detsis_ham.json indirir, bu
betik --dosya ile o dosyadan ayni paketi uretir.

Ilk calismada servis cevaplarinin bicimi beklenenden farkliysa betik durur ve ham cevaplari birakir:
kesif/detsis_ham.tar.gz dosyasini gonderin.
"""
from __future__ import annotations

import json
import re
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request

from app.seeds import ROOT, rules, write

UA = "n3-seed-builder/1.0 (veri tohumu; https://cesitliilanlar.com)"
RAW = ROOT / "kesif" / "detsis_ham"

SOURCE = {
    "key": "detsis_kurumlar",
    "label": "DETSİS kamu kurumları",
    "publisher": "Cumhurbaşkanlığı Dijital Dönüşüm Ofisi (DETSİS)",
    "title": "Devlet Teşkilatı Merkezi Kayıt Sistemi",
    "url": "https://www.detsis.gov.tr/",
    "license": "Kamu kurumunun herkese açık teşkilat kaydı; yalnız DETSİS numarası, birim adı, üst birim, statü ve "
               "kurum hiyerarşisi alınır (kişi verisi yok).",
    "attribution": "Kaynak: DETSİS",
    "official": True,
    "use": "Kurum DETSİS rozeti isteyince güven yöneticisine numaranın resmî kayıttaki adını göstermek (onay yine "
           "yöneticinindir).",
    "retention": "Liste yenilenince paket yeniden üretilir; kapanan birim arşivlenir.",
    "stored": "DETSİS numarası, birim adı (Türkçe, İngilizce), üst birim, statü, kurum hiyerarşisi",
}

SMALL = {"ve", "ile", "veya", "ya", "da", "de", "için", "ki", "mi"}
_LOWER = str.maketrans({"I": "ı", "İ": "i"})
_UPPER = str.maketrans({"i": "İ", "ı": "I"})


def tr_title(text: str) -> str:
    """'ANKARA BÜYÜKŞEHİR BELEDİYESİ BAŞKANLIĞI' -> 'Ankara Büyükşehir Belediyesi Başkanlığı'; 've', 'ile' kucuk,
    T.C., TBMM gibi noktali ya da kisa kisaltmalar oldugu gibi. Karisik yazilmis ad degismez."""
    t = " ".join(str(text or "").split())
    if not t.isupper():
        return t
    out = []
    for i, w in enumerate(t.split(" ")):
        low = w.translate(_LOWER).lower()
        if "." in w or (len(w) <= 4 and w.isalpha() and low not in SMALL and not re.search(r"[aeıioöuü]", low)):
            out.append(w)                                 # T.C., TBMM, SGK
        elif i and low in SMALL:
            out.append(low)
        else:
            parts = re.split(r"([-/(])", low)
            out.append("".join(p[:1].translate(_UPPER).upper() + p[1:] for p in parts))
    return " ".join(out)


def pick(d: dict, *names: str):
    """Alan adlari servis surumune gore degisebilir: ilk dolu olan."""
    for n in names:
        v = d.get(n)
        if v not in (None, "", []):
            return v
    return None


def items(payload) -> tuple[list[dict], int | None]:
    """Servis cevabi {data: [...], totalCount} ya da {data: {data: [...]}} ya da duz liste."""
    data = payload.get("data") if isinstance(payload, dict) else payload
    total = payload.get("totalCount") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        total = data.get("totalCount", total)
        data = data.get("data") or data.get("items") or []
    return (data if isinstance(data, list) else []), total


def code_of(x: dict) -> str | None:
    v = pick(x, "detsisNo", "detsisNumarasi", "DETSISNo", "detsisno")
    v = re.sub(r"\D", "", str(v)) if v is not None else ""
    return v if 4 <= len(v) <= 12 else None


class Client:
    def __init__(self, cfg: dict, keep_raw: bool):
        self.base, self.gap, self.keep_raw = cfg["api"].rstrip("/"), float(cfg["gap_seconds"]), keep_raw
        self.max = int(cfg["max_requests"])
        self.n = 0
        self.seen_kinds: set[str] = set()

    def get(self, path: str, params: dict | None = None, kind: str = ""):
        if self.n >= self.max:
            raise SystemExit(f"istek siniri ({self.max}) asildi; ayarlardaki max_requests artirilabilir")
        url = f"{self.base}/{path.lstrip('/')}" + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", "Accept-Version": "v1",
                                                   "Referer": "https://www.detsis.gov.tr/", "Origin": "https://www.detsis.gov.tr"})
        if self.n:
            time.sleep(self.gap)
        self.n += 1
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    body = r.read()
                break
            except urllib.error.HTTPError as e:
                if e.code in (404, 400):
                    return None
                if attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
            time.sleep(5 * (attempt + 1))
        if self.keep_raw or kind not in self.seen_kinds:   # her cevap turunden ilki saklanir
            RAW.mkdir(parents=True, exist_ok=True)
            (RAW / f"{self.n:05d}_{kind or 'x'}.json").write_bytes(body)
            self.seen_kinds.add(kind)
        return json.loads(body)


class Replay:
    """Tarayicida toplanan cevaplar (detsis_tarayici.js): anahtar 'yol?parametreler', deger servis cevabi."""

    def __init__(self, path: str):
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or not isinstance(doc.get("ham"), dict):
            raise SystemExit(f"{path}: detsis_tarayici.js ciktisi degil")
        self.ham, self.day = doc["ham"], str(doc.get("tarih") or "")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.day):
            raise SystemExit(f"{path}: tarih alani yok")
        self.n = self.missing = 0

    def get(self, path: str, params: dict | None = None, kind: str = ""):
        self.n += 1
        key = path.lstrip("/") + ("?" + urllib.parse.urlencode(params) if params else "")
        if key not in self.ham:
            self.missing += 1
        return self.ham.get(key)


def crawl(cfg: dict, client, limit_pages: int | None = None, day: str | None = None) -> list[dict]:
    day = day or time.strftime("%Y-%m-%d")
    top, _ = items(client.get(cfg["top"].format(date=day), kind="ust_menu"))
    if not top:
        raise SystemExit("ust menu bos geldi; kesif/detsis_ham icindeki cevaba bakin")
    keep_main = cfg.get("only_main", True)
    max_depth, page_size = int(cfg["max_depth"]), int(cfg["page_size"])
    queue = [(x, 1, None) for x in top]
    out: dict[str, dict] = {}
    seen: set[str] = set()
    pages = 0
    while queue:
        x, depth, parent = queue.pop(0)
        uid = pick(x, "id", "birimId")
        if uid is None or str(uid) in seen:          # ayni birim iki ustun altinda: ilk (en ust) yeri
            continue
        seen.add(str(uid))
        label = tr_title(pick(x, "birimAdi", "adi", "ad") or "")
        code = code_of(x)
        info = {}
        if not code:
            d, _ = items(client.get(cfg["detail"], {"birimId": uid, "pageSize": 10, "page": 1}, kind="kunye") or {})
            info = d[0] if d else {}
            code = code_of(info)
        me = parent
        if code and label and code not in out:
            rec = {"kind": "public_body", "key": "detsis_" + code, "scheme": "detsis", "code": code,
                   "label": label[:200], "level": min(depth, 8)}
            en = " ".join(str(pick(x, "ingilizceAdi", "birimIngilizceAdi") or pick(info, "ingilizceAdi") or "").split())
            if en:
                rec["label_en"] = en[:200]
            if parent:
                rec["parent"] = parent
            st = pick(info, "statuAdi") or pick(x, "statuAdi")
            if st:
                rec["status"] = str(st)[:80]
            h = pick(info, "kurumHiyerarsisi") or pick(x, "kurumHiyerarsisi")
            if h:
                rec["hierarchy"] = " ".join(str(h).split())[:600]
            out[code] = rec
            me = rec["key"]
        if depth >= max_depth:
            continue
        page = 1
        while True:
            kids, total = items(client.get(cfg["children"].format(date=day, id=uid),
                                           {"pageSize": page_size, "page": page}, kind="alt_birimler") or {})
            pages += 1
            for k in kids:
                if not keep_main or k.get("anaKurumMu") is not False:
                    queue.append((k, depth + 1, me))
            if not kids or len(kids) < page_size or (total is not None and page * page_size >= int(total)):
                break
            page += 1
        if limit_pages and pages >= limit_pages:
            break
        if len(out) and len(out) % 200 == 0:
            print(f"{len(out)} birim, {client.n} istek", flush=True)
    return list(out.values())


def pack_raw() -> str:
    out = ROOT / "kesif" / "detsis_ham.tar.gz"
    with tarfile.open(out, "w:gz") as t:
        t.add(RAW, arcname="detsis_ham")
    return str(out)


def main(argv: list[str]) -> None:
    cfg = rules("detsis_kurumlar")
    if "--dosya" in argv:
        i = argv.index("--dosya")
        if i + 1 >= len(argv):
            raise SystemExit("--dosya detsis_ham.json")
        replay = Replay(argv[i + 1])
        recs = crawl(cfg, replay, day=replay.day)
        print(f"{len(recs)} birim, {replay.n} cevap okundu, {replay.missing} cevap dosyada yok")
        return finish(cfg, recs, replay.day.replace("-", "."))
    trial = "--deneme" in argv
    client = Client(cfg, keep_raw=trial)
    try:
        recs = crawl(cfg, client, limit_pages=5 if trial else None)
    except (SystemExit, OSError, ValueError, KeyError, TypeError) as e:
        print(f"durdu: {e}")
        if "timed out" in str(e) or isinstance(e, TimeoutError):
            print("servis bu sunucudan acilmiyor: app/seeds/detsis_tarayici.js ile tarayicidan toplayin (README)")
        if RAW.exists():
            print(f"ham cevaplar: {pack_raw()} (bu dosyayi gonderin)")
        raise SystemExit(1) from None
    print(f"{len(recs)} birim, {client.n} istek")
    if trial:
        for r in recs[:15]:
            print(json.dumps(r, ensure_ascii=False))
        print(f"ham cevaplar: {pack_raw()}")
        return
    if len(recs) < int(cfg["min_records"]):
        print(f"ham cevaplar: {pack_raw()} (bu dosyayi gonderin)")
    finish(cfg, recs, time.strftime("%Y.%m.%d"))


def finish(cfg: dict, recs: list[dict], version: str) -> None:
    if len(recs) < int(cfg["min_records"]):
        raise SystemExit(f"liste beklenenden kisa ({len(recs)} birim)")
    src = SOURCE | {"version": version}
    out = write(src, recs, "DETSIS kamu birimleri (049 veri tohumu, kind=public_body). Uretici: python -m "
                "app.seeds.detsis (ayarlar db/seed/rules/detsis_kurumlar.json). Elle duzenlenmez.")
    levels = {lv: sum(1 for r in recs if r["level"] == lv) for lv in sorted({r["level"] for r in recs})}
    print(f"{out}: {len(recs)} birim, duzeyler {levels}")


if __name__ == "__main__":
    main(sys.argv[1:])
