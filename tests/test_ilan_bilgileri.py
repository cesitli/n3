"""Verilen cevap ilandan ve metinden sessizce dusmez: sozlukteki her tur ve ilan islemi icin. Veritabani gerekmez."""
import pytest

from app import actions, catalog, seo
from app.agent import listing_text
from app.agent.listing_card import option_list
from app.agent.match import preview
from app.cards.schema import SingleSelect
from tests.ekran import isler
from tests.onayli import onayli


@onayli("ilan-bilgi-kaybolmaz", "ilan-arama")
@pytest.mark.parametrize("tur,islem", isler.sunan_isler())
def test_her_cevap_ilanda_metinde_ve_aramada(tur, islem):
    # turun butun alanlari + kartlarda ve sablonda sorulan iki soru daha
    ek = [SingleSelect(type="single_select", id=f"ek_{n}", label=f"Ek soru {n}", options=option_list(("Evet", "Hayır"), 2)) for n in (1, 2)]
    cevaplar = [*isler.cevaplar(tur, islem, en_cok=99), *(isler.cevap(c, c.options[0].id) for c in ek)]
    r = isler.kayit(tur, islem, cevaplar)
    tutar = actions.money_question(islem)["id"]
    pv = preview(r)
    gorunen = {f["label"] for f in pv["fields"]}
    assert {a["label"] for a in cevaplar} <= gorunen, "Cevap ilanda yok"
    if p := pv.get("product"):
        yuz = {f["label"] for f in p["facts"]} | {o["label"] for o in p.get("options", ())} | {next(a["label"] for a in cevaplar if a["id"] == tutar)}
        assert gorunen <= yuz, "Cevap ürün ilanında yok"
        assert p["price"]["amount"] == 450
        assert set(catalog.listing_for(tur).get("options", ())) <= {o["id"] for o in p.get("options", ())}, "Alıcının seçeceği seçenek yok"
    metne = {f["id"]: f["cevap"] for f in listing_text.facts(r)}
    assert {a["id"] for a in cevaplar} - {tutar} <= set(metne), "Cevap ilan metnine gitmiyor"
    assert "Samsun" in metne[listing_text.PLACE] and tutar not in metne
    x = {**pv, "type": tur, "area": {"city": "Samsun"}, "text": "Kısa metin."}
    assert seo.listing_description(x).startswith("450 TL") and len(seo.listing_description(x)) > 60, "Google açıklaması fiyatla başlamıyor ya da çok kısa"
