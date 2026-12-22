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
