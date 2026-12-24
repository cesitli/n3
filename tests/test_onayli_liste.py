"""Onayli ekran listesi ile denemeleri birbirini tutar; PR denetimi. Veritabani ve tarayici gerekmez."""
import re
from pathlib import Path

import pytest

from scripts import pr_denetimi as d
from tests.onayli import satirlar

TESTS = Path(__file__).parent


def _denenen() -> set[str]:
    out = set()
    for f in TESTS.rglob("test_*.py"):
        for m in re.finditer(r"^@onayli\(([^)]*)\)", f.read_text(encoding="utf-8"), re.M):
            out |= set(re.findall(r'"([a-z0-9-]+)"', m.group(1)))
    return out


def test_her_onayli_satirin_denemesi_var():
    assert set(satirlar()) == _denenen()


LISTE = "- `a-bir`: Birinci.\n- `a-iki`: İkinci.\n"
GOVDE = "Ne değişti: x\n\n**Kaldırılan:** {}\n"


@pytest.mark.parametrize("yeni,govde,sorun", [
    (LISTE, GOVDE.format("yok"), None),
    (LISTE + "- `a-uc`: Üçüncü.\n", GOVDE.format("yok"), None),                  # eklemek serbest
    (LISTE, "Yeni özellik.", "Kaldırılan"),
    (LISTE, GOVDE.format(""), "Kaldırılan"),
    ("- `a-bir`: Birinci.\n", GOVDE.format("yok"), "a-iki"),
    ("- `a-bir`: Birinci.\n", GOVDE.format("`a-iki`, ibrahim onayladı"), None),
    ("- `a-bir`: Başka.\n- `a-iki`: İkinci.\n", GOVDE.format("yok"), "a-bir"),     # anlami degisen satir da yazilir
])
def test_liste_ve_aciklama(yeni, govde, sorun):
    s = d.sorunlar(LISTE, yeni, set(), set(), govde)
    assert (not s) if sorun is None else any(sorun in x for x in s), s


def test_kaybolan_deneme_ve_uc_yazilmadan_gecmez():
    s = d.sorunlar(LISTE, LISTE, {"tests/test_x.py::test_a", "GET /v1/x"}, {"tests/test_x.py::test_b"}, GOVDE.format("yok"))
    assert len(s) == 1 and "test_a" in s[0] and "GET /v1/x" in s[0]
    assert not d.sorunlar(LISTE, LISTE, {"tests/test_x.py::test_a"}, set(), GOVDE.format("test_a: `test_b` ile birleşti"))


def test_dosyadan_deneme_ve_uclar():
    assert d.izler("tests/test_x.py", "async def test_a(client):\n    pass\ndef test_b():\n    pass\n") == {
        "tests/test_x.py::test_a", "tests/test_x.py::test_b"}
    assert d.izler("app/api/routes.py", '@router.post("/v1/a")\n@router.get("/v1/b/{id}")\n') == {"POST /v1/a", "GET /v1/b/{id}"}


FARK = """diff --git a/app/x.py b/app/x.py
--- a/app/x.py
+++ b/app/x.py
@@ -1,4 +1,3 @@
--- eski not
-tasinan = 1
-# yorum
-kural = {"plan"}
-
+kural = {"satis"}
diff --git a/app/y.py b/app/y.py
--- a/app/y.py
+++ b/app/y.py
@@ -0,0 +1 @@
+    tasinan = 1
diff --git a/tests/test_x.py b/tests/test_x.py
--- a/tests/test_x.py
+++ b/tests/test_x.py
@@ -1,2 +1 @@
-    n = 3
-    assert n == 3
+    assert n
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +0,0 @@
-eski
"""


def test_silinen_satirlar_tasinan_ve_yorum_haric():
    assert d.silinen_satirlar(FARK) == {"app/x.py": ['kural = {"plan"}'], "tests/test_x.py": ["assert n == 3"]}


@pytest.mark.parametrize("govde,gecer", [
    ("**Kaldırılan:** yok", False),
    ("## Silinenler\n\nyok\n", False),
    ("## Silinenler\n\n- `app/x.py`: plan işleri listedeydi.\n", False),                       # yerine ne geldigi yok
    ("## Silinenler\n\n- `app/x.py`: yok. Yerine: yok\n", False),
    ("## Silinenler\n\n- `app/z.py`: plan işleri listedeydi. Yerine: satış işleri geldi.\n", False),
    ("- `app/x.py`: plan işleri listedeydi. Yerine: satış işleri geldi.\n", False),               # bolumun disinda
    ("## Silinenler\n<!-- - `app/x.py`: plan işleri listedeydi. Yerine: satış işleri geldi. -->\n", False),
    ("## Silinenler\r\n\r\n- `app/x.py`: plan işleri listedeydi.\r\n  **Yerine:** satış işleri geldi.\r\n\r\n## Denendi\r\n", True),
])
def test_silinen_satirin_yerine_ne_geldigi_yazilir(govde, gecer):
    s = d.aciklanmayan({"app/x.py": ['kural = {"plan"}']}, govde)
    assert (not s) if gecer else (len(s) == 1 and "app/x.py" in s[0]), s


def test_silinen_yoksa_bolum_istenmez():
    assert not d.aciklanmayan({}, "**Kaldırılan:** yok")
