"""Platform katalogu: tohum dosyasi, veritabani satirlarindan kurma, oneriler (veritabani gerekmez)."""
import json

import pytest

from app import catalog
from app.agent.booking import catalog as booking_catalog
from app.agent.booking import guess_type
from app.agent.journeys import ROUTES, journey_for, kind_label
from app.places.trades import by_key, trade_for


@pytest.fixture(autouse=True)
def _reset():
    yield
    catalog.set_current(None)


def _seed_rows():
    data = json.loads(catalog.SEED_PATH.read_text(encoding="utf-8"))
    return catalog._seed_rows(data)


def test_seed_is_complete():
    c = catalog.load_seed()
    assert set(ROUTES) <= set(c.journeys)
    assert catalog.OTHER_TYPE in c.types and list(c.types)[-1] == catalog.OTHER_TYPE
    assert "painting" in c.all_categories and c.cat_labels["plumbing"] == "tesisatçı"
    assert all(t.trade is None or t.trade in c.by_key for t in c.types.values())


def test_db_catalog_adds_new_types_without_code():
    rows = _seed_rows()
    rows["trade"].append(("akvaryum", {"label": "akvaryumcu", "words": ["akvaryum"], "cats": ["pet_store"]}))
    rows["service_type"].insert(0, ("yoga", {"label": "Yoga stüdyosu", "trade": None, "words": ["yoga studyo"],
                                             "services": [{"name": "Grup dersi", "minutes": 60}]}))
    catalog.set_current(catalog.build(rows, "db"))
    assert trade_for("Akvaryumum için bakım lazım", "get_service").key == "akvaryum"
    assert guess_type("Yoga stüdyom için randevu vereceğim") == "yoga"
    keys = [t["key"] for t in booking_catalog()]
    assert keys[0] == "yoga" and keys[-1] == "diger"


def test_bad_rows_are_skipped_and_journeys_fall_back():
    rows = _seed_rows()
    rows["trade"].append(("bozuk", {"label": "bozuk"}))          # words/cats yok
    rows["journey"] = [("rent", {"label": "Kiralama"})]          # eksik metin
    rows["service_type"] = [r for r in rows["service_type"] if r[0] != "diger"]
    catalog.set_current(catalog.build(rows, "db", fallback=catalog.load_seed()))
    assert by_key("bozuk") is None
    assert journey_for("rent").confirm_label.startswith("Bu bilgilerle kiralama")
    assert "diger" in catalog.current().types
    assert kind_label("sell_asset") == "Satış" and kind_label("offer_booking") == "Randevu sayfası"
    assert kind_label("yok") == "Genel"


def test_journey_text_comes_from_catalog():
    rows = _seed_rows()
    rows["journey"] = [(k, {**a, "wa_text": "deneme metni"} if k == "buy" else a) for k, a in rows["journey"]]
    catalog.set_current(catalog.build(rows, "db"))
    assert journey_for("buy").wa_text == "deneme metni"
    assert journey_for(None).key == "get_service"


@pytest.mark.parametrize(("text", "key"), [
    ("Akvaryum bakımı", "akvaryum_bakimi"), ("Çatı / oluk", "cati_oluk"), ("1", ""), ("", "")])
def test_slug(text, key):
    assert catalog.slug(text) == key
