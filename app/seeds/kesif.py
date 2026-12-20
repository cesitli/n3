"""Kaynak kesfi: yalniz Turkiye'den acilan sitelerin (DETSIS, TUIK Siniflama Sunucusu) sayfa yapisini kaydeder.

Gelistirme ortami bu sitelere baglanamaz; uretici yazmadan once sayfalarin, formlarin, baglantilarin ve (DETSIS
gibi tek sayfalik uygulamalarda) betiklerdeki servis adreslerinin gercek hali gerekir. Bu arac sunucuda bir kez
calisir, birkac sayfayi araliklarla indirir ve hepsini tek dosyada toplar: kesif/<kaynak>.tar.gz (icinde sayfalar
ve rapor.txt). Kisisel veri istemez, giris yapmaz, form gondermez. Ayarlar db/seed/rules/kesif.json.

  python -m app.seeds.kesif detsis tuik
"""
from __future__ import annotations

import html
import re
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.seeds import ROOT, rules

UA = "n3-seed-builder/1.0 (veri tohumu; https://cesitliilanlar.com)"
OUT = ROOT / "kesif"
API = re.compile(r"""["'`]((?:https?://[^"'`\s]+)?/(?:api|services?|ws|rest)/[^"'`\s]{1,200}|[^"'`\s]{1,120}\.(?:asmx|svc|do)(?:\?[^"'`\s]*)?|[A-Za-z]{4,60}Ws(?:/[^"'`\s]*)?)["'`]""")


def decode(body: bytes, ctype: str) -> str:
    m = re.search(r"charset=([\w-]+)", ctype or "") or re.search(rb"""charset=["']?([\w-]+)""", body[:4000])
    cs = m.group(1) if m else None
    cs = cs.decode() if isinstance(cs, bytes) else cs
    for enc in filter(None, (cs, "utf-8", "cp1254")):
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("latin-1")


def fetch(url: str) -> tuple[int, str, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(5_000_000)
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", "") if e.headers else "", e.read(200_000)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, "", str(e).encode()


def describe(url: str, page: str) -> tuple[list[str], list[str]]:
    """Sayfa ozeti (rapor satirlari) ve izlenebilecek baglantilar."""
    lines = []
    if t := re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I):
        lines.append("  baslik: " + " ".join(html.unescape(t.group(1)).split())[:200])
    for f in re.finditer(r"<form\b([^>]*)>(.*?)</form>", page, re.S | re.I):
        act = re.search(r"""action=["']([^"']*)""", f.group(1))
        names = re.findall(r"""<(?:input|select|textarea)\b[^>]*name=["']([^"']+)""", f.group(2), re.I)
        lines.append(f"  form: {act.group(1) if act else '-'} alanlar={sorted(set(names))[:40]}")
    links = []
    for h in re.findall(r"""(?:href|src)=["']([^"'#]+)""", page, re.I):
        u = urllib.parse.urljoin(url, html.unescape(h))
        if u.startswith("http") and u not in links:
            links.append(u)
    lines += [f"  baglanti: {u}" for u in links[:300]]
    lines += [f"  servis: {s}" for s in sorted(set(API.findall(page)))[:200]]
    return lines, links


def explore(name: str, cfg: dict, gap: float) -> Path:
    dest = OUT / name
    dest.mkdir(parents=True, exist_ok=True)
    follow = re.compile(cfg["follow"])
    queue, seen, report = list(cfg["start"]), set(), []
    hosts = {urllib.parse.urlsplit(u).hostname for u in cfg["start"]}
    n = 0
    while queue and n < int(cfg["max_pages"]):
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        if n:
            time.sleep(gap)
        status, ctype, body = fetch(url)
        n += 1
        ext = ".js" if "javascript" in ctype or url.split("?")[0].endswith(".js") else (
            ".html" if "html" in ctype or not ctype else ".bin")
        (dest / f"{n:03d}{ext}").write_bytes(body)
        report.append(f"[{n:03d}] {status} {ctype} {len(body)} bayt {url}")
        print(report[-1], flush=True)
        if status != 200:
            report.append("  hata: " + decode(body[:300], ctype).replace("\n", " ")[:300])
            (dest / "rapor.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
            continue
        page = decode(body, ctype)
        lines, links = describe(url, page)
        report += lines
        (dest / "rapor.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
        for u in links:
            host = urllib.parse.urlsplit(u).hostname
            is_js = u.split("?")[0].endswith(".js")
            if host in hosts and u not in seen and (follow.search(u) and (cfg.get("scripts") or not is_js)):
                queue.append(u)
    (dest / "rapor.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    out = OUT / f"{name}.tar.gz"
    with tarfile.open(out, "w:gz") as t:
        t.add(dest, arcname=name)
    return out


def main(argv: list[str]) -> None:
    cfg = rules("kesif")
    names = argv or list(cfg["sources"])
    for name in names:
        if name not in cfg["sources"]:
            raise SystemExit(f"bilinmeyen kaynak: {name} (secenekler: {', '.join(cfg['sources'])})")
        out = explore(name, cfg["sources"][name], float(cfg["gap_seconds"]))
        print(f"{name}: {out}")


if __name__ == "__main__":
    main(sys.argv[1:])
