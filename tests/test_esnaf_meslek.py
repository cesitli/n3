"""Esnaf meslek kollari tohumu (027). Veritabani kurali: db/tests/027_esnaf_meslek_test.sql."""
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SEED = json.loads((ROOT / "db" / "seed" / "esnaf_meslek.json").read_text(encoding="utf-8"))
_spec = importlib.util.spec_from_file_location("esnaf_meslek_build", ROOT / "db" / "seed" / "esnaf_meslek_build.py")
etl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(etl)
KEY = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
HEAD = ("SEKTOR KODU", "SEKTOR TANIM", "MESLEK KODU", "MESLEK TANIM", "NACE REV. 2.1 KODU ", "NACE REV.2.1 TANIM")


def test_seed_shape():
    sectors, jobs = SEED["sectors"], SEED["occupations"]
    assert (len(sectors), len(jobs)) == (11, 184)
    assert SEED["source"]["version"] == "2026.03"
    skeys = {s["key"] for s in sectors}
    codes = [c for j in jobs for c in j["nace"]]
    assert len(codes) == len(set(codes)) == 1534          # her NACE kodu tek meslek kolunda
    for j in jobs:
        assert KEY.match(j["key"]) and j["parents"][0] in skeys and j["nace"]
        assert j["key"] == "esnaf_" + j["code"].replace(".", "").lower()
        assert 1 <= len(j["label"]) <= 80
    assert {s["label"] for s in sectors} >= {"Ağaç işleri", "Yapı sanatları", "Gıda, tarım"}


def test_turkish_sentence_case():
    assert etl.sentence("AĞAÇ İŞLERİ") == "Ağaç işleri"
    assert etl.sentence("İNŞAAT") == "İnşaat"
    assert etl.sentence("ILIK SU") == "Ilık su"


def test_build_and_reject_inconsistent_rows():
    rows = [HEAD,
            ("A", "AĞAÇ İŞLERİ", "A.02", "Kerestecilik", "16.11.01", "Kereste imalatı"),
            ("A", "AĞAÇ İŞLERİ", "A.01", "İkinci el eşya ticareti", "47.79.04", "Kullanılmış mobilya"),
            (None, None, None, None, None, None)]
    d = etl.build(rows, "t", "x.xlsx")
    assert [j["key"] for j in d["occupations"]] == ["esnaf_a01", "esnaf_a02"]
    assert d["sectors"] == [{"key": "esnaf_a", "code": "A", "label": "Ağaç işleri", "official_label": "AĞAÇ İŞLERİ"}]
    with pytest.raises(ValueError, match="iki meslek"):
        etl.build(rows + [("A", "AĞAÇ İŞLERİ", "A.01", "İkinci el eşya ticareti", "16.11.01", "x")], "t", "x")
    with pytest.raises(ValueError, match="bozuk"):
        etl.build([HEAD, ("A", "AĞAÇ İŞLERİ", "B.01", "Yanlış", "16.11.01", "x")], "t", "x")
    with pytest.raises(ValueError, match="baslik"):
        etl.build([("X",) * 6], "t", "x")
