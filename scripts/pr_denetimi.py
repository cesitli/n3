"""PR neyi kaldiriyor: sessizce kaybolan onayli ozellik, deneme ya da uc varsa hata verir. Eklemeye karismaz.

  python scripts/pr_denetimi.py <taban-commit> <pr-commit>        (PR aciklamasi PR_ACIKLAMASI ortam degiskeninde)

Kurallar:
- Aciklamada "Kaldırılan:" satiri vardir; kaldirilan yoksa "yok" yazar.
- docs/Onayli-Ekranlar.md'den cikan ya da metni degisen satirin kimligi aciklamada gecer (proje sahibinin onayiyla).
- Kaybolan deneme (test) ya da API ucu aciklamada adiyla gecer.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

LISTE = "docs/Onayli-Ekranlar.md"
SATIR = re.compile(r"^- `([a-z0-9-]+)`: (.+)$", re.M)
KALDIRILAN = re.compile(r"^[\s>*_#-]*Kaldırılan(?:lar)?[*_ ]*:[*_ ]*([^\s*_].*)$", re.M | re.I)
TEST = re.compile(r"^(?:async )?def (test_\w+)", re.M)
UC = re.compile(r"^@\w*router\.(get|post|put|patch|delete)\(\s*[\"']([^\"']+)", re.M)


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


def main() -> int:
    taban, pr = sys.argv[1:3]
    s = sorunlar(_git("show", f"{taban}:{LISTE}"), _git("show", f"{pr}:{LISTE}"), _topla(taban), _topla(pr), os.environ.get("PR_ACIKLAMASI", ""))
    for x in s:
        print("::error::" + x if os.environ.get("GITHUB_ACTIONS") else "HATA: " + x)
    if not s:
        print("Sessizce kaldırılan bir şey yok.")
    return bool(s)


if __name__ == "__main__":
    sys.exit(main())
