"""Fiyat birimi kalemden gelir, isletme kendi birimini yazar ve sistem ogrenir (083)."""
import json
import uuid

import psycopg
import pytest

from app import actions, catalog
from app.agent import booking, pagelearn, typebuild
from app.agent.orders import qty_text
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)
from tests.test_page_setup_db import PAGE, _learn, new_type  # noqa: F401  (fixture)

needs_db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
OK = {"KG": "kg", "m2": "m²", "LİTRE": "litre", "kisi": "kişi", "Tabak": "tabak", "yarım gün": "yarım gün", "100gr": "100 gr", "/ saat": "saat"}
BAD = ("5 TL", "tl", "lira", "https://x", "<b>", "çok uzun bir birim adı", "05321234567", "kg/ay")


@pytest.mark.parametrize(("said", "unit"), OK.items())
def test_own_unit_is_cleaned(said, unit):
    assert catalog.clean_unit(said, actions.page_setup().units) == unit
    assert booking.Service(name="Kalem", unit=said).unit == unit


def test_bad_unit_is_refused():
    for v in BAD:
        assert catalog.clean_unit(v) is None, v
        with pytest.raises(ValueError):
            booking.Service(name="Kalem", unit=v)
    assert booking.Service(name="Kalem", unit=" ").unit is None


def test_unit_comes_from_the_item():
    got = {n: typebuild.item_unit(n, None) for n in
           ("Süzme bal", "Zeytinyağı", "Fayans döşeme", "Aroma terapi masajı", "Matematik dersi", "Karavan kiralık", "Saç kesimi", "Protez tırnak")}
    assert got == {"Süzme bal": "kg", "Zeytinyağı": "litre", "Fayans döşeme": "m²", "Aroma terapi masajı": "seans",
                   "Matematik dersi": "ders", "Karavan kiralık": "gün", "Saç kesimi": None, "Protez tırnak": None}


def test_type_record_and_model_units_win_over_words(monkeypatch):
    t = catalog.make_type("deneme_bal", {"label": "Balcı", "offerings": [{"name": "Süzme bal", "minutes": 30, "unit": "Kavanoz"},
                                                                        {"name": "Petek", "minutes": 30, "unit": "5 TL"}]})
    assert typebuild.item_unit("Süzme bal", t) == "kavanoz" and typebuild.item_unit("Petek", t) is None
    assert booking.type_choice(t)["services"][0]["unit"] == "kavanoz" and "unit" not in booking.type_choice(t)["services"][1]
    out = typebuild.TypeOut.model_validate({"label": "Kebapçı", "offerings": [{"name": "Adana", "minutes": 30, "unit": "Porsiyon"}], "unit": "tl"})
    assert typebuild.offers_from(out) == [{"name": "Adana", "minutes": 30, "unit": "porsiyon"}]
    assert "unit" not in typebuild.attrs_from(out, hint=None, business=False, item=True)
    kind = catalog.make_type("deneme_kumas", {"label": "İpek", "unit": "top"})
    assert typebuild.item_unit("İpek kumaş", None, kind) == "top"


def test_order_line_uses_the_unit():
    assert [qty_text({"qty": 2, "name": "Bal", **u}) for u in ({"unit": "kg"}, {"unit": "100 gr"}, {})] == ["2 kg Bal", "2 × 100 gr Bal", "2 × Bal"]


@needs_db
def test_unit_rule_is_the_same_in_the_database():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        ok = lambda v: c.execute("SELECT core.unit_ok(%s)", (v,)).fetchone()[0]
        assert all(ok(v) for v in OK.values()) and not any(ok(v) for v in (*BAD, None, ""))
        assert c.execute("SELECT attributes #>> '{setup,unit_words,kg,0}' FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' "
                         "AND name = 'offer_booking'").fetchone()[0]


@needs_db
async def test_unit_is_learned_per_item(client, new_type):  # noqa: F811
    c, t = new_type
    page = {**PAGE, "units": ["porsiyon"], "items": [{"k": "manti", "name": "Mantı", "unit": "porsiyon"}, {"k": "corba", "name": "Çorba"}]}
    _learn(c, t, 4, page)
    d = _learn(c, t, 1, {**page, "items": [{"k": "manti", "name": "Mantı", "unit": "kg"}, {"k": "corba", "name": "Çorba"}]})
    assert {"name": "Mantı"} in d["items"]                      # 4 porsiyon + 1 kg: ikisi de 5 degil
    d = _learn(c, t, 1, page)
    assert {"name": "Mantı", "unit": "porsiyon"} in d["items"] and {"name": "Çorba"} in d["items"]
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        _learn(c, t, 1, {**page, "items": [{"k": "manti", "name": "Mantı", "unit": "5 TL"}]})
    from app.db.pool import owner_tx

    async with owner_tx(uuid.uuid4()) as conn:
        await catalog.fetch(conn, t)
        await pagelearn.warm(conn, [t])
    assert typebuild.item_unit("mantı", catalog.get(t)) == "porsiyon" and typebuild.item_unit("Çorba", catalog.get(t)) is None
    assert booking.page_units(t)[0] == "porsiyon"


@needs_db
def test_new_type_keeps_the_unit_the_model_wrote():
    k = "deneme_" + uuid.uuid4().hex[:8]
    with psycopg.connect(ADMIN) as c:
        i = uuid.uuid4()
        c.execute("INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES (%s, %s, 'person', 'K', 'private', 'active', 'user')", (i, i))
        c.execute("SELECT set_config('app.owner_id', %s, true)", (str(i),))
        mk = lambda key, u: c.execute("SELECT core.type_create(%s, %s)", (key, json.dumps({"label": "Deneme", "words": [k], "unit": u}))).fetchone()[0]
        assert mk(k, "litre") == k
        assert c.execute("SELECT attributes ->> 'unit' FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = %s", (k,)).fetchone()[0] == "litre"
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            mk(k + "x", "5 tl")
        c.rollback()
