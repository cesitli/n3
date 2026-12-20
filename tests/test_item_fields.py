"""Kalem alanlari (045): her kalemin kendi turu; alanlar katalogdan (miras), cevaplar kalemde (veritabani gerekmez)."""
import pytest
from pydantic import ValidationError

from app import catalog
from app.agent.booking import Service, Setup, apply_fields, kind_choices
from app.agent.typebuild import TypeOut, attrs_from
from app.web import _offer_line
from tests.test_booking import BASE


@pytest.fixture(autouse=True)
def _reset():
    yield
    catalog.set_current(None)


def test_seed_kinds_have_valid_fields():
    for t in catalog.current().types.values():
        ids = [f.id for f in t.fields]
        assert len(ids) == len(set(ids)) <= catalog.MAX_FIELDS
        for f in t.fields:
            assert f.type in catalog.FIELD_TYPES and (f.type not in ("choice", "multi") or f.options)
    assert {"konut", "otomobil", "cep_telefonu", "giyim", "gomlek", "kol_saati", "konaklama", "ozel_ders"} <= {
        c["key"] for c in kind_choices()}


def test_fields_are_inherited_and_child_extends():
    ids = [f.id for f in catalog.fields_for("gomlek")]
    assert ids[:2] == ["beden", "renk"] and "yaka" in ids         # giyim + gomlek
    assert [f.id for f in catalog.fields_for("ders")] == [f.id for f in catalog.fields_for("ozel_ders")]  # sayfa turu
    assert catalog.fields_for("kuafor") == [] and catalog.fields_for(None) == []


@pytest.mark.parametrize("name,key", [
    ("Slim fit gömlek", "gomlek"), ("3+1 Daire", "konut"), ("iPhone 13", "cep_telefonu"), ("Kot pantolon", "giyim"),
    ("Deluxe oda", "konaklama"), ("Casio saati", "kol_saati"), ("2015 Renault Clio araba", "otomobil"),
    ("Ders (60 dk)", "ozel_ders"), ("Saç kesimi", None), ("Damat tıraşı", None),
])
def test_kind_for_item_name(name, key):
    t = catalog.kind_for(name)
    assert (t.key if t else None) == key


def test_db_type_fields_without_code():
    rows = catalog._seed_rows({"type": [
        {"key": "tekne", "label": "Tekne", "item_words": ["tekne", "yat"],
         "fields": [{"id": "boy", "label": "Boy", "type": "number", "unit": "m"},
                    {"id": "kabin", "label": "Kabin", "type": "choice", "options": ["1", "2", "3"]},
                    {"id": "bozuk", "label": "Bozuk", "type": "choice"},          # secenegi yok: atlanir
                    {"id": "Kötü id", "label": "x"}]}]})                         # gecersiz id: atlanir
    catalog.set_current(catalog.build(rows, "db"))
    assert [f.id for f in catalog.fields_for("tekne")] == ["boy", "kabin"]
    assert catalog.kind_for("Gulet yat").key == "tekne"


def test_spec_validation():
    s = Service.model_validate({"name": "Gömlek", "kind": "gomlek", "specs": [
        {"k": "beden", "label": "Beden", "v": ["S", "M", "S"]}, {"label": "Manşet", "v": "Düğmeli"}]})
    assert s.specs[0].v == ["S", "M"] and s.specs[1].k is None
    for bad in ({"label": "Telefon", "v": "0532 111 22 33"},        # iletisim bilgisi olamaz
                {"label": "", "v": "x"}, {"label": "Renk", "v": []}, {"k": "Kötü", "label": "a", "v": "b"}):
        with pytest.raises(ValidationError):
            Service.model_validate({"name": "Gömlek", "specs": [bad]})
    with pytest.raises(ValidationError):   # ayni ozellik iki kez
        Service.model_validate({"name": "Gömlek", "specs": [{"label": "Renk", "v": "a"}, {"label": "renk", "v": "b"}]})


def test_apply_fields_uses_catalog_label_unit_and_types():
    s = Service.model_validate({"name": "3+1 Daire", "kind": "konut", "specs": [
        {"k": "brut_m2", "label": "eski ad", "v": "1.250"}, {"k": "oda", "label": "Oda", "v": ["3+1"]},
        {"k": "yok_alan", "label": "Site içi", "v": "Evet"}]})
    apply_fields(s, catalog.fields_for("konut"))
    m2, oda, own = s.specs
    assert (m2.label, m2.v, m2.unit) == ("Brüt alan", "1250", "m²")
    assert oda.v == "3+1" and own.k is None and own.label == "Site içi"
    bad = Service.model_validate({"name": "Daire", "kind": "konut", "specs": [{"k": "brut_m2", "label": "x", "v": "çok"}]})
    with pytest.raises(ValueError):
        apply_fields(bad, catalog.fields_for("konut"))


def test_specs_reach_public_page():
    setup = Setup.model_validate({**BASE, "capabilities": ["quote"], "services": [
        {"name": "3+1 Daire", "kind": "konut", "specs": [{"k": "oda", "label": "Oda sayısı", "v": "3+1"},
                                                          {"k": "brut_m2", "label": "Brüt alan", "v": "120", "unit": "m²"}]},
        {"name": "Kira danışmanlığı"}]})
    o = setup.offerings()
    assert o[0]["specs"][1] == {"k": "brut_m2", "label": "Brüt alan", "v": "120", "unit": "m²"} and "specs" not in o[1]
    assert "Oda sayısı: 3+1 · Brüt alan: 120 m²" in _offer_line(o[0])


def test_model_item_fields_are_checked_by_core():
    out = TypeOut.model_validate({"label": "Tekne", "words": ["tekne"], "goods": True, "fields": [
        {"id": "boy", "label": "Boy", "type": "number", "unit": "m"},
        {"id": "fiyat", "label": "Fiyat", "type": "number"},                       # fiyat alani olmaz
        {"id": "boy", "label": "Boy 2", "type": "text"},                           # yinelenen id
        {"id": "renk", "label": "Renk", "type": "choice", "options": []},          # secenegi yok
        {"id": "Motor Gücü", "label": "Motor gücü", "type": "number", "unit": "hp"}]})
    a = attrs_from(out, hint="tekne", business=False, item=True)
    assert [f["id"] for f in a["fields"]] == ["boy", "motor_gucu"]
    assert a["item_words"] and "routes" in a
    assert "fields" not in attrs_from(out, hint="tekne", business=False)          # kalem degilse alan yok
