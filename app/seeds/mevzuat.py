"""Kanunlarin resmi metni: mevzuat.gov.tr'deki PDF'ler maddelere ayrilir, db/seed/laws/<no>.json olarak yazilir.

  python -m app.seeds.mevzuat            hepsi (kanunlar.json'daki liste)
  python -m app.seeds.mevzuat 5237 6502  yalniz bunlar

Kanun degisince yeniden calistirilir; hangi gun okundugu kayitta durur ve cevapta yazar. pdftotext (poppler-utils) gerekir.
Yururlukten kalkmis (mulga) maddeler alinmaz. Dipnotlar (hangi kanunla degisti) metinden cikar: madde bugunku haliyle okunur.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import httpx

from app.seeds import ROOT, rules

OUT = ROOT / "db" / "seed" / "laws"
_ART = re.compile(r"^\s*((?:EK |Ek |GEÇİCİ |Geçici )?)(?:MADDE|Madde)\s+(\d+)(?:\s*/\s*([A-ZÇĞİÖŞÜ])\b)?\s*[.]?\s*[-–—]?\s*(.*)$")
_END = re.compile(r"^\s*(?:\d+ SAYILI (?:KANUN|ANAYASA)\S* .*(?:EK VE DEĞİŞİKLİK|DEĞİŞİKLİK)|.*İŞLENEMEYEN HÜKÜMLER|\d+\s+SAYILI KANUNA EK)")
_PART = re.compile(r"^\s*(?:[A-ZÇĞİÖŞÜ]+\s+)?(?:KİTAP|KISIM|BÖLÜM|AYIRIM)\b")
_GONE = re.compile(r"^\W*\(?\s*(?:Mülga|İptal|Mülga madde|Madde mülga)\b", re.I)


def _pages(text: str) -> list[str]:
    """Sayfa altindaki dipnotlar (tek basina bir numarayla baslar) atilir."""
    out = []
    for page in text.split("\f"):
        for line in page.split("\n"):
            if re.fullmatch(r"\d{1,3}", line.rstrip()):
                break
            out.append(line)
    return out


def _clean(lines: list[str]) -> str:
    t = re.sub(r"\s+", " ", " ".join(lines)).strip()
    t = re.sub(r"(?<=[a-zçğıöşüâî.,;:)”’…])\d{1,3}(?=[\s.,;)]|$)", "", t)           # dipnot numarasi
    t = re.sub(r"\((?:Ek|Değişik|Mülga|Yeniden düzenleme)[^()]{0,30}:[^()]{0,90}\)\s*", "", t)
    return re.sub(r"(?<!^)\s*(?=\(\d{1,2}\) [A-ZÇĞİÖŞÜ])", "\n", t).strip()


def articles(text: str) -> list[dict]:
    out: list[dict] = []
    head: list[str] = []                 # maddeden onceki kisa satirlar: basligi
    body: list[str] | None = None
    for line in _pages(text):
        if _END.match(line) and out:
            break
        m = _ART.match(line)
        if m:
            title = _clean(head[-2:]).strip(" :") if head else ""
            if out and body is not None and head:
                del body[-len(head):]
            body = [m.group(4)]
            no = f"{m.group(1).strip().capitalize().replace('i̇', 'i') + ' ' if m.group(1).strip() else ''}{m.group(2)}{'/' + m.group(3) if m.group(3) else ''}"
            out.append({"no": no, "title": title, "body": body})
            head = []
            continue
        t = line.strip()
        if _PART.match(line):
            head = []
            continue
        if body is not None:
            body.append(line)
        if t and len(t) <= 110 and not re.search(r"[.;,:]\d*$", t) and not t.startswith("(") and re.match(r"[A-ZÇĞİÖŞÜIVX0-9]", t) and (len(line) - len(line.lstrip()) >= 4):
            head.append(line)
        elif t:
            head = []
    done = []
    for a in out:
        text_ = _clean(a["body"])
        if len(text_) < 15 or _GONE.match(text_):
            continue
        if a["no"][0].isdigit() and any(x["no"] == a["no"] for x in done):     # sondaki dipnotta gecen madde numarasi
            continue
        title = re.sub(r"\d+$", "", a["title"]).strip()
        done.append({"no": a["no"], **({"title": title[:160]} if title else {}), "text": text_})
    return done


def fetch(law: dict, book: dict) -> dict:
    where = {"no": law["no"], "tertip": law.get("tertip", 5)}
    for left in (3, 2, 1, 0):             # site arada bir cevap vermiyor
        try:
            r = httpx.get(book["url"].format(**where), timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
            break
        except httpx.TransportError:
            if not left:
                raise
    r.raise_for_status()
    if not r.content.startswith(b"%PDF"):
        raise ValueError(f"{law['no']}: PDF gelmedi")
    text = subprocess.run(["pdftotext", "-layout", "-", "-"], input=r.content, capture_output=True, check=True).stdout.decode("utf-8")
    return {"no": law["no"], "name": law["name"], "short": law["short"], "url": book["page"].format(**where),
            "read": date.today().isoformat(), "articles": articles(text)}


def main(only: set[int]) -> int:
    book = rules("kanunlar")
    OUT.mkdir(parents=True, exist_ok=True)
    todo = [x for x in book["laws"] if not only or x["no"] in only]
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(lambda x: fetch(x, book), todo))
    for law, d in zip(todo, got, strict=True):
        if len(d["articles"]) < 5:
            raise SystemExit(f"{law['no']}: metin ayrilamadi ({len(d['articles'])} madde)")
        (OUT / f"{law['no']}.json").write_text(json.dumps(d, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
        print(law["no"], law["short"][0], len(d["articles"]), "madde")
    return 0


if __name__ == "__main__":
    sys.exit(main({int(x) for x in sys.argv[1:]}))
