"""Resmi sozluklerden is turu (111): uretilen dosya kurala uyar, katalogla cakismaz (veritabani gerekmez)."""
import json

from app import catalog, directory
from app.seeds import ROOT, dictypes

FILE = ROOT / "db" / "seed" / "dictionary_types.json"


def test_file_is_up_to_date():
    """Dosya elle duzenlenmez: kural ya da sozluk degisince `python -m app.seeds.dictypes` ile yeniden uretilir."""
    assert json.loads(FILE.read_text(encoding="utf-8")) == json.loads(json.dumps(dictypes.build(), ensure_ascii=False))


def test_types_follow_the_rule():
    d = dictypes.build()
    seed = {t["key"] for t in json.loads((ROOT / "db" / "seed" / "catalog.json").read_text(encoding="utf-8"))["type"]}
    keys = [t["key"] for t in d["types"]]
    assert len(keys) == len(set(keys)) and not set(keys) & seed and len(keys) > 300
    for t in d["types"]:
        a = t["attributes"]
        assert catalog.KEY_RE.match(t["key"]) and a["pages"] == "content" and a["origin"]["by"] == "dictionary"
        assert set(a.get("parents", [])) <= seed
        catalog.make_type(t["key"], a)   # katalog okuyabilir
    schemes = {t["attributes"]["origin"]["scheme"] for t in d["types"]}
    assert schemes == {"esnaf_meslek", "cpa"}


def test_covered_and_left_out():
    """Katalogda adi olan meslek yeni tur olmaz; iki sozcuklu "Oto boyacılık" ev boyacisina dusmez. Ozel nitelikli
    (saglik) ve yasak konular (silah, ilac, tutun) tur olmaz."""
    d = dictypes.build()
    cov = {c["label"]: c["type"] for c in d["covered"]}
    assert cov.get("Marangozluk") == "marangoz" and "Oto boyacılık" not in cov
    labels = {t["attributes"]["label"] for t in d["types"]}
    assert "Oto boyacılık" in labels
    codes = {t["attributes"]["origin"]["code"] for t in d["types"] if t["attributes"]["origin"]["scheme"] == "cpa"}
    assert not any(c.startswith(("25.4", "21", "12")) for c in codes)
    assert "Diş laboratuvarlarının faaliyetleri" not in labels


def test_content_rule_for_dictionary_type_pages():
    """Sozluk turunun il sayfasi da yalniz icerikle dizine girer; tohum turunun il sayfasi her zaman."""
    gated = catalog.make_type("manavlik", {"label": "Manavlık", "pages": "content"})
    seed = catalog.make_type("elektrik", {"label": "elektrikçi"})
    empty = {"district": None, "items": [], "posts": [], "guide": []}
    assert directory.indexable({**empty, "type": seed})
    assert not directory.indexable({**empty, "type": gated})
    assert directory.indexable({**empty, "type": gated, "posts": [{"id": 1}]})
    assert not directory.indexable({**empty, "district": "İlkadım", "type": seed})


def test_long_official_names_are_not_cut_mid_phrase():
    """Uzun resmi ad sayfa basligina sigmazsa ilk virgulden onceki tam ad alinir; yarim tamlama ya da "ve" ile
    kesilmis ad uydurulmaz, sigmayan kayit tur olmaz."""
    assert dictypes._short("Kol saatleri, masa ve duvar saatleri", 30) == "Kol saatleri"
    assert dictypes._short("Elektrik dağıtım ve kontrol cihazları ve aksamları", 30) is None
    assert dictypes._short("Gıda, içecek ve tütün işleme makineleri ve parçaları", 30) is None
    assert dictypes._short("Asansör, yürüyen merdiven kurulumu, bakımı, onarımı", 30, single=True) == "Asansör"
    assert dictypes._short("Makinelerin, cihazların onarım ve bakım hizmetleri", 30, single=True) is None
    d = dictypes.build()
    assert all(len(t["attributes"]["label"]) <= 30 for t in d["types"])
