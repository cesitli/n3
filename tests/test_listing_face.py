"""Urun ilaninin yuzu (Anayasa 13.16): ad, fiyat, secenekler turun kaydindan kurulur. Veritabani gerektirmez."""
import json

import pytest

from app import catalog, seo
from app.agent import listing_card, listing_face
from app.agent.flow import FlowError
from app.agent.match import preview

SIZE = {"type": "multi_select", "id": "beden", "label": "Beden", "options": [{"id": "s", "label": "S"}, {"id": "m", "label": "M"}]}


def _a(i, label, value, raw=None, comp=None, shared=True):
    return {"id": i, "label": label, "value": value, "raw": raw if raw is not None else value, "shared": shared,
            "type": (comp or {}).get("type", "single_select"), "comp": comp or {}}


def _job(answers=(), *, kind="sell_asset", type_key="giyim", obj="giyim", action="satmak", **extra):
    return {"id": None, "kind": kind, "phase": "pick_providers", "role_name": "business", "role_label": None, "role_sensitive": False,
            "goal_summary": "", "constraints": {"type": type_key, "matrix": {"object": obj, "action": action}, "answers": list(answers), **extra}}


WOMAN, SIZES = _a("cinsiyet", "Kimin için", "Kadın"), _a("beden", "Beden", "S, M", ["s", "m"], SIZE)
PRICE = _a("fiyat", "Fiyat", "450 TL", 450, {"type": "number", "id": "fiyat", "label": "Fiyat"})


def test_product_types_come_from_the_dictionary():
    faces = {k for k in catalog.current().types if catalog.listing_for(k).get("face")}
    assert {"urun", "giyim", "gomlek", "cep_telefonu", "kol_saati"} <= faces
    assert not faces & {"konut", "arsa", "otomobil", "konaklama", "terzi", "boya"}
    assert catalog.listing_for("gomlek")["options"] == ("beden", "renk") and not catalog.listing_for("gomlek")["nouns"]


def test_listing_only_fields_do_not_reach_page_items():
    assert "teslimat" in {f.id for f in catalog.listing_fields("giyim")} and "teslimat" not in {f.id for f in catalog.fields_for("giyim")}
    # telefonun kendi durum secenekleri genel olani ezer
    d = next(f for f in catalog.listing_fields("cep_telefonu") if f.id == "durum")
    assert "Yenilenmiş" in d.options
    assert "durum" in {f.id for f in listing_card.open_fields("giyim", [])}


@pytest.mark.parametrize("job,name", [
    (_job([WOMAN]), "Kadın giyim"),
    (_job([WOMAN], product={"noun": "Tişört"}), "Kadın tişört"),
    (_job([WOMAN], product={"own": "Keten yazlık elbise"}), "Keten yazlık elbise"),
    (_job(obj="gömlek", type_key="gomlek"), "Satılık gömlek"),
    (_job([_a("marka", "Marka", "Apple"), _a("model", "Model", "iPhone 13"), _a("hafiza", "Hafıza", "128 GB")], type_key="cep_telefonu",
          obj="iphone 13"), "Apple 128 GB iphone 13"),
    (_job([_a("marka", "Marka", "Gizli", shared=False)], type_key="kol_saati", obj="kol saati"), "Satılık kol saati"),
])
def test_name(job, name):
    assert preview(job)["title"] == name


def test_noun_is_asked_only_when_the_object_is_generic():
    assert "Tişört" in listing_face.owner_view(_job())["nouns"]
    for j in (_job(obj="erkek gömleği"), _job(obj="kışlık etekler"), _job(product={"noun": "Mont"}), _job(product={"own": "Yelek"})):
        assert listing_face.owner_view(j)["nouns"] == []


def test_price_options_and_facts():
    p = preview(_job([WOMAN, SIZES, PRICE, _a("durum", "Durumu", "Sıfır")]))
    assert p["product"]["tag"] == "Satılık ürün" and p["product"]["price"] == {"value": "450 TL", "amount": 450}
    assert p["product"]["options"] == [{"id": "beden", "label": "Beden", "values": ["S", "M"]}]
    assert [f["label"] for f in p["product"]["facts"]] == ["Kimin için", "Durumu"] and p["product"]["condition"] == "NewCondition"
    assert len(p["fields"]) == 4                                         # oneriler ve arama butun bilgileri gormeye devam eder
    later = preview(_job([{**PRICE, "value": "Fiyatı sonra konuşalım", "raw": None}]))["product"]
    assert "amount" not in later["price"] and "price" not in preview(_job())["product"]


def test_other_listings_and_demands_keep_their_layout():
    for j in (_job(type_key="konut", obj="daire"), _job(type_key=None, obj="koltuk"), _job(kind="buy", action="almak", obj="telefon", type_key="cep_telefonu")):
        assert "product" not in preview(j) and listing_face.owner_view(j) is None
    assert preview(_job(type_key="konut", obj="daire"))["title"] == "Satılık daire"
    assert preview(_job(kind="create_listing", action="kiraya vermek", obj="elbise"))["product"]["tag"] == "Kiralık ürün"


@pytest.mark.parametrize("text", ["ab", "x" * 81, "Elbise 0532 111 22 33", "Elbise www.ornek.com", "<b>Elbise</b>"])
def test_own_name_is_checked(text):
    with pytest.raises(FlowError):
        listing_face.check_name(text)


def test_structured_data_needs_a_real_price():
    pv = preview(_job([WOMAN, PRICE, _a("durum", "Durumu", "İkinci el")], product={"noun": "Mont"}))
    x = {**pv, "type": "giyim", "url": "https://x/is/1", "until": "2027-01-05T00:00:00+00:00", "area": {"city": "Samsun"}}
    d = json.loads(seo.listing_json_ld(x))
    assert d["@type"] == "Product" and d["offers"]["price"] == 450 and d["offers"]["itemCondition"].endswith("/UsedCondition")
    assert seo.listing_title(x) == "Kadın mont – Satılık giyim, Samsun"
    assert seo.listing_title({**x, "title": "Satılık gömlek"}) == "Satılık gömlek – Samsun"
    assert seo.listing_description({**x, "text": "Kadın mont."}) == "450 TL · Kadın mont. Durumu: İkinci el"      # kisa metin tamamlanir
    x["product"] = {**pv["product"], "price": {"value": "Fiyatı sonra konuşalım"}}
    assert json.loads(seo.listing_json_ld(x))["@type"] == "Offer" and seo.listing_description({**x, "text": "Kadın mont."}).startswith("Kadın mont.")
    home = {**preview(_job([PRICE], type_key="konut", obj="daire")), "text": "Satılık daire."}
    assert seo.listing_description(home) == "450 TL · Satılık daire."


def test_thin_text_is_completed_in_search():
    j = _job([WOMAN, SIZES, PRICE, _a("kumas", "Kumaş", "Pamuk"), _a("kalip", "Kalıp", "Regular")], product={"noun": "Tişört"})
    d = seo.listing_description({**preview(j), "text": "Regular kalıptır."})
    assert d == "450 TL · Regular kalıptır. Kimin için: Kadın · Beden: S, M · Kumaş: Pamuk"
    long = "Kadın tişört, pamuk kumaştan ve regular kalıpta. S ve M bedenleri var."
    assert seo.listing_description({**preview(j), "text": long}) == "450 TL · " + long


def test_listing_questions_add_up_along_the_parents():
    ids = [f.id for f in catalog.listing_fields("gomlek")]
    assert {"durum", "teslimat", "mevsim", "kullanim", "desen", "yaka"} <= set(ids) and len(ids) == len(set(ids))


def test_terms_name_price_and_photos():
    from app.agent.match import TERMS

    shown = [t for t in TERMS if "görünür:" in t or t.startswith("Görünen:")]
    assert len(shown) == 2 and all("fiyat" in t and "resim" in t for t in shown)
