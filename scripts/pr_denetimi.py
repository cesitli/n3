"""PR neyi kaldiriyor: sessizce kaybolan onayli ozellik, deneme ya da uc varsa hata verir. Eklemeye karismaz.

  python scripts/pr_denetimi.py <taban-commit> <pr-commit>        (PR aciklamasi PR_ACIKLAMASI ortam degiskeninde)

Kurallar:
- Aciklamada "Kaldırılan:" satiri vardir; kaldirilan yoksa "yok" yazar.
- docs/Onayli-Ekranlar.md'den cikan ya da metni degisen satirin kimligi aciklamada gecer (proje sahibinin onayiyla).
- Kaybolan deneme (test) ya da API ucu aciklamada adiyla gecer.
- Urun dosyasindan (app, db) satir silindiyse ya da var olan bir denemenin beklentisi degistiyse, aciklamadaki "Silinenler" bolumunde
  o dosya icin bir satir vardir: ne silindi, "Yerine:" ne geldi. Yalniz yeri degisen satir, bos satir ve yorum sayilmaz.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import Counter

LISTE = "docs/Onayli-Ekranlar.md"
SATIR = re.compile(r"^- `([a-z0-9-]+)`: (.+)$", re.M)
KALDIRILAN = re.compile(r"^[\s>*_#-]*Kaldırılan(?:lar)?[*_ ]*:[*_ ]*([^\s*_].*)$", re.M | re.I)
TEST = re.compile(r"^(?:async )?def (test_\w+)", re.M)
UC = re.compile(r"^@\w*router\.(get|post|put|patch|delete)\(\s*[\"']([^\"']+)", re.M)

SILINENLER = re.compile(r"^#+[ \t]*Silinenler\b[^\n]*\n(.*?)(?=^#{1,2}[ \t]|\Z)", re.M | re.S | re.I)
BEKLENTI = re.compile(r"\bassert\b|\bexpect\(|pytest\.raises")
YORUM = ("#", "//", "/*", "* ", "--", "<!--")


def silinen_satirlar(fark: str) -> dict[str, list[str]]:
    """Dosya -> karsiligi PR'da birebir bulunmayan silinmis satirlar. fark: git diff -U0 --no-renames."""
    eksi: dict[str, list[str]] = {}
    arti: Counter[str] = Counter()
    yol, govde = "", False
    for x in fark.splitlines():
        if x.startswith("diff --git "):
            govde = False
        elif x.startswith("@@"):
            govde = True
        elif not govde:
            if x.startswith("--- a/"):
                yol = x[6:].strip()
        elif x.startswith("+"):
            arti[x[1:].strip()] += 1
        elif x.startswith("-"):
            eksi.setdefault(yol, []).append(x[1:].strip())
    out: dict[str, list[str]] = {}
    for yol, satirlar in eksi.items():
        for x in satirlar:
            if arti[x] > 0:         # yalniz yeri degismis
                arti[x] -= 1
            elif re.search(r"\w", x) and not x.startswith(YORUM) and (yol.startswith(("app/", "db/")) or (yol.startswith("tests/") and BEKLENTI.search(x))):
                out.setdefault(yol, []).append(x)
    return out


def aciklanmayan(silinen: dict[str, list[str]], aciklama: str) -> list[str]:
    """Silinenler bolumunde ne silindigi ve yerine ne geldigi yazmayan dosyalar."""
    m = SILINENLER.search(re.sub(r"<!--.*?-->", "", aciklama.replace("\r", ""), flags=re.S))
    # bir madde, sonraki maddeye kadar surer
    maddeler = re.split(r"^[ \t]*[-*][ \t]+", m.group(1), flags=re.M)[1:] if m else []
    out = []
    for yol, satirlar in sorted(silinen.items()):
        yazilan = [re.search(r"^(.*?)Yerine[ *]*:[ *]*(.*)$", x.replace(f"`{yol}`", "", 1), re.S | re.I) for x in maddeler if f"`{yol}`" in x]
        if not any(y and all(len(re.findall(r"\w{2,}", p)) >= 2 for p in y.groups()) for y in yazilan):
            out.append(f"`{yol}`: {len(satirlar)} satır silindi ama \"Silinenler\" bölümünde ne silindiği ve yerine ne geldiği yazmıyor. "
                       f"Şöyle yazın: - `{yol}`: <silinen davranış>. Yerine: <şimdi ne oluyor>. Silinenlerden biri: {satirlar[0][:120]}")
    return out


def izler(yol: str, metin: str) -> set[str]:
    """Dosyadaki denemeler ve API uclari."""
    if yol.startswith("tests/"):
        return {f"{yol}::{n}" for n in TEST.findall(metin)}
    return {f"{m.upper()} {p}" for m, p in UC.findall(metin)}


def sorunlar(eski_liste: str, yeni_liste: str, eski: set[str], yeni: set[str], aciklama: str) -> list[str]:
    out = []
    if not KALDIRILAN.search(aciklama):
        out.append('PR açıklamasında "Kaldırılan:" satırı yok. Kaldırılan ya da davranışı değişen bir şey yoksa "Kaldırılan: yok" yazın.')
    a, b = dict(SATIR.findall(eski_liste)), dict(SATIR.findall(yeni_liste))
    for k in a:
        if a[k] != b.get(k) and k not in aciklama:
            out.append(f"Onaylı özellik `{k}` listeden {'değişti' if k in b else 'çıktı'}: \"{a[k]}\". Bu, proje sahibinin onayıyla olur; "
                       "onaylandıysa kimliğini ve nedenini açıklamadaki Kaldırılan satırına yazın.")
    # dosya degistiren deneme kaybolmus sayilmaz
    kalan = {x.rsplit("::", 1)[-1] for x in yeni}
    kayip = sorted(x for x in eski - yeni if x.rsplit("::", 1)[-1] not in kalan and x.rsplit("::", 1)[-1] not in aciklama)
    if kayip:
        out.append("Şunlar kayboldu ama açıklamada yazmıyor (yanlışlıkla silindiyse geri koyun, bilerekse Kaldırılan satırına adını yazın): "
                   + ", ".join(kayip[:20]))
    return out


def _git(*a: str) -> str:
    r = subprocess.run(["git", *a], capture_output=True, text=True, encoding="utf-8")
    return r.stdout if r.returncode == 0 else ""


def _topla(commit: str) -> set[str]:
    yollar = [y for y in _git("ls-tree", "-r", "--name-only", commit, "tests", "app").splitlines() if y.endswith(".py")]
    return set().union(*(izler(y, _git("show", f"{commit}:{y}")) for y in yollar))


def ozet(silinen: dict[str, list[str]]) -> None:
    """Silinen satirlarin kendisi: yerelde ekrana, GitHub'da kontrolun ozet sayfasina."""
    if not silinen:
        return
    metin = "Silinen ya da değişen satırlar (yalnız yeri değişenler hariç):\n"
    for yol, satirlar in sorted(silinen.items()):
        metin += f"\n{yol} ({len(satirlar)})\n" + "".join(f"    - {x[:200]}\n" for x in satirlar[:60])
    if yer := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(yer, "a", encoding="utf-8") as f:
            f.write("````text\n" + metin.replace("````", "") + "````\n")
    else:
        print(metin)


def main() -> int:
    taban, pr = sys.argv[1:3]
    silinen = silinen_satirlar(_git("diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff", taban, pr))
    ozet(silinen)
    s = sorunlar(_git("show", f"{taban}:{LISTE}"), _git("show", f"{pr}:{LISTE}"), _topla(taban), _topla(pr), os.environ.get("PR_ACIKLAMASI", ""))
    s += aciklanmayan(silinen, os.environ.get("PR_ACIKLAMASI", ""))
    for x in s:
        print("::error::" + x if os.environ.get("GITHUB_ACTIONS") else "HATA: " + x)
    if not s:
        print("Sessizce kaldırılan bir şey yok.")
    return bool(s)


if __name__ == "__main__":
    sys.exit(main())
