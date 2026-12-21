"""Satan / sunan tarafin kartlari (072): sorular tur katalogundan ve islem sozlugunden, bicimi cekirdekten."""
from app import actions
from app.agent import listing_card as lc
from app.cards.core_cards import describe_answer
from app.cards.schema import ModelCardDraft
from app.places.trades import trade_for

ACT = [{"id": "next", "kind": "submit", "label": "Devam"}]


def _draft(*comps, prefill=None):
    return ModelCardDraft.model_validate({"title": "Ev", "components": list(comps), "prefill": prefill or {}, "actions": ACT})


def test_item_type_is_the_thing_not_the_trade():
    """Kendi evini satan emlakci degildir: turu satilan sey belirler."""
    for text, key in (("Evimi satmak istiyorum", "konut"), ("3+1 daire satıyorum", "konut"),
                      ("Arabamı satmak istiyorum", "otomobil"), ("tarlamı satacağım", "arsa")):
        assert lc.item_type("sell_asset", text).key == key, text
    assert lc.item_type("sell_asset", "evcil hayvan") is None
    assert lc.item_type("get_service", "Evimi boyatmak istiyorum") is None   # talep tarafi degismedi
    assert trade_for("dükkanımı satmak istiyorum", "sell_asset") is None
    assert trade_for("kiralık ev arıyorum", "rent").key == "emlak"


def test_seller_card_drops_distance_and_turns_range_into_one_price():
    d = lc.fit(_draft(
        {"type": "location", "id": "konum", "label": "Evin konumu", "radius_options": [5, 10, 20, 50]},
        {"type": "range", "id": "beklenti", "label": "Fiyat beklentin", "min": 1000000, "max": 20000000, "unit": "TL"},
        prefill={"konum": {"area_id": "İstanbul", "district": "Fatih"}, "beklenti": {"from": 1, "to": 2}}),
        "sell_asset", "konut")
    loc, price = d.components
    assert loc.radius_options == [] and d.prefill == {"konum": {"area_id": "İstanbul", "district": "Fatih"}}
    q = actions.money_question("sell_asset")
    assert (price.type, price.id, price.label, price.unit) == ("number", q["id"], q["label"], "TL")
    assert price.short == "Fiyat" and price.later_label == "Fiyatı sonra konuşalım"
    assert describe_answer(loc, {"state": "answered", "value": {"area_id": "İstanbul", "district": "Fatih"}}) == "İstanbul / Fatih"
    assert describe_answer(price, {"state": "answered", "value": 3500000.0}) == "3500000 TL"
    assert describe_answer(price, {"state": "skipped"}) == "Fiyatı sonra konuşalım"


def test_other_ranges_and_demand_side_stay():
    km = {"type": "range", "id": "km", "label": "Kilometre", "min": 0, "max": 400000, "unit": "km"}
    butce = {"type": "range", "id": "butce", "label": "Bütçen", "min": 0, "max": 100, "unit": "TL"}
    loc = {"type": "location", "id": "konum", "label": "Nerede?"}
    assert [c.type for c in lc.fit(_draft(km), "sell_asset", None).components] == ["range"]
    d = _draft(butce, loc)
    assert lc.fit(d, "buy", "konut") is d and d.components[1].radius_options


def test_type_fields_come_from_catalog():
    """Modelin kendi secenekleri degil, turun alanindakiler; on-dolgu secenek adiyla da eslesir."""
    d = lc.fit(_draft({"type": "single_select", "id": "oda", "label": "Kaç oda?", "options": [{"id": "x", "label": "3+1"}]},
                      prefill={"oda": "3+1"}), "sell_asset", "konut")
    c = d.components[0]
    assert "3+1" in [o.label for o in c.options] and len(c.options) > 3
    assert d.prefill["oda"] == next(o.id for o in c.options if o.label == "3+1")


def test_model_options_kept_when_catalog_has_none():
    """Marka katalogda serbest metin: modelin somut secenekleri kalir (kullanici yazmaz, dokunur)."""
    d = lc.fit(_draft({"type": "single_select", "id": "marka", "label": "Hangi marka?", "options": [
        {"id": "apple", "label": "Apple"}, {"id": "samsung", "label": "Samsung"}]}, prefill={"marka": "apple"}), "sell_asset", "cep_telefonu")
    assert d.components[0].type == "single_select" and d.components[0].label == "Marka" and d.prefill == {"marka": "apple"}


def test_details_card_asks_what_is_left():
    asked = [{"id": "oda", "label": "Oda sayısı"}, {"id": "isitma", "label": "Isınma"}]
    d = lc.details_draft("sell_asset", "konut", asked, {"brut_m2": "120"})
    ids = [c.id for c in d.components]
    assert "cevre" in ids and ids[-1] == "fiyat" and not {"oda", "isitma"} & set(ids) and len(ids) <= 5
    assert next(c for c in d.components if c.id == "cevre").type == "multi_select"
    assert d.prefill == {"brut_m2": 120} and not any(c.required for c in d.components)
    d = lc.details_draft("sell_asset", "konut", asked, {}, {"kat", "cevre", "fiyat"})   # bos gecilen alan sorulmaz, tutar sorulur
    assert "cevre" not in [c.id for c in d.components] and d.components[-1].id == "fiyat"
    # Turu bilinmeyen seyde yalniz tutar; o da soruldiysa kart yok
    assert [c.id for c in lc.details_draft("sell_asset", None, [], {}).components] == ["fiyat"]
    assert lc.details_draft("sell_asset", None, [{"id": "fiyat", "label": "Fiyat"}], {}) is None
    assert lc.details_draft("buy", "konut", [], {}) is None


def test_model_gets_fields_not_yet_asked():
    f = {x["id"]: x for x in lc.model_fields("konut", [{"id": "oda", "label": "Oda sayısı"}])}
    assert "oda" not in f and f["cevre"]["cok_secim"] and f["brut_m2"]["birim"] == "m²"


def test_fee_step_is_data():
    s = actions.paid_step("sell_asset")
    ids = [x["id"] for x in actions.get("sell_asset").steps]
    assert s["price"] == "listing_fee" and ids.index(s["id"]) < ids.index("publish")
    assert actions.paid_step("buy") is None and actions.money_question("buy") is None
