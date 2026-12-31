"""Islem onerisinin bicim denetimi (061): veritabani gerektirmez."""
from app.agent import actionbuild


def test_key_comes_from_label_not_model():
    k, a = actionbuild.build({"label": "Dilekçe yazmak", "akis": "record", "key": "x; drop",
                              "sorular": ["Kime yazılacak", {"id": "Konu!", "soru": "Konusu ne?"}], "risk": "legal"})
    assert k == "dilekce_yazmak" and a["flow"] == "record" and a["outcomes"] == ["prepared", "gave_up"]
    qs = [s for s in a["steps"] if s["label"].endswith("?")]
    assert [q["label"] for q in qs] == ["Kime yazılacak?", "Konusu ne?"] and qs[1]["id"] == "konu"
    assert a["steps"][-1]["id"] == "close" and a["entry"] == ["chat"]


def test_refusals():
    assert actionbuild.build({"label": "Tahlil yorumlatmak", "akis": "record", "sorular": ["Ne?"],
                              "risk": "health"}) == "ozel nitelikli alan"
    assert actionbuild.build({"label": "Bir şey", "akis": "teleport", "sorular": ["Ne?"]}) == "akis gecersiz"
    assert actionbuild.build({"label": "Bir şey", "akis": "record", "sorular": []}) == "soru yok"
    assert actionbuild.build({"label": "<a href=x>", "akis": "record", "sorular": ["Ne?"]}) == "ad gecersiz"
    assert actionbuild.build(None) == "oneri yok"


def test_quote_proposal_inherits_flow_tail_and_after_steps():
    _, a = actionbuild.build({"label": "Avukat bulmak", "akis": "quote", "sorular": ["Konu ne?"], "risk": "legal",
                              "karsi": "avukatlardan", "yerinde": True})
    ids = [s["id"] for s in a["steps"]]
    assert ids[0] == "konu_ne" and "quotes" in ids and a["counterpart"] == "avukatlardan" and a["local"] is True
    assert a["after"] and "quote_selected" in a["outcomes"]


def test_proposer_rule():
    assert actionbuild.runs_for_proposer("active", {"flow": "quote", "risk": "money"})
    assert actionbuild.runs_for_proposer("proposed", {"flow": "record", "risk": "legal"})
    assert actionbuild.runs_for_proposer("proposed", {"flow": "quote", "risk": "normal"})
    # Proje sahibinin karari (25 Aralik 2026): para ve hukuk da sorulmadan yurur; saglik ve kapali alan bekler
    assert actionbuild.runs_for_proposer("proposed", {"flow": "quote", "risk": "money"})
    assert not actionbuild.runs_for_proposer("proposed", {"flow": "quote", "risk": "health"})
    assert not actionbuild.runs_for_proposer("proposed", {"flow": "quote", "risk": "normal", "area": "ise_alim"})
    assert not actionbuild.runs_for_proposer("archived", {"flow": "record", "risk": "normal"})


def test_model_nulls_do_not_throw_away_the_turn():
    """Model bos alanlari null yazabilir ("vazgec": null). Butun tur gecersiz sayilip yedek karta dusulmez."""
    from app.agent.intents import TurnOut

    t = TurnOut.model_validate({"reply": "Tamam.", "kind": "new_action", "vazgec": None, "care": None,
                                "ready": None, "facts": None, "suggestions": None, "card": None})
    assert (t.vazgec, t.care, t.ready, t.facts, t.suggestions, t.card) == (False, False, False, {}, [], None)


def test_document_action_is_named_after_its_document():
    base = {"label": "Fatura kesmek", "akis": "record", "sorular": ["Kime?"]}
    assert actionbuild.build(base)[1]["result"] == "Fatura hazırlandı"
    assert actionbuild.build({**base, "label": "Dilekçe yazmak", "belge": "İtiraz dilekçesi"})[1]["result"] == "İtiraz dilekçesi hazırlandı"


def test_result_name_is_the_models_but_checked():
    base = {"label": "Aidat toplamak", "akis": "plan", "sorular": ["Kimlerden?"], "risk": "money"}
    assert actionbuild.build({**base, "sonuc": "aidat toplandı."})[1]["result"] == "Aidat toplandı"
    for bad in (None, "", "ok", "500 TL alındı", "x" * 41, "a@b.com"):
        assert "result" not in actionbuild.build({**base, "sonuc": bad})[1], bad


def test_closed_areas_come_from_data():
    job = {"akis": "listing", "sorular": ["Ne?"], "risk": "legal"}
    assert actionbuild.build({**job, "label": "Personel bulmak"})[1]["area"] == "ise_alim"
    assert actionbuild.build({**job, "label": "Kampanya açmak", "alan": "bagis"})[1]["area"] == "bagis"      # model isaretledi
    assert "area" not in actionbuild.build({**job, "label": "Kayıp ilanı vermek", "alan": "uydurma"})[1]
    assert "area" not in actionbuild.build({**job, "label": "İş aracı kiralamak"})[1]
    assert "area" not in actionbuild.build({**job, "label": "İş başvuru mektubu yazmak", "akis": "record"})[1]    # kendi belgesi


def test_model_made_action_never_charges():
    for flow in actionbuild.FLOWS:
        a = actionbuild.build({"label": "Deneme işi", "akis": flow, "sorular": ["Ne?"], "risk": "money"})[1]
        assert not [x for x in a["steps"] if x["primitive"] == "ledger" or x.get("price")], flow


def test_name_with_contact_is_refused():
    assert isinstance(actionbuild.build({"label": "0532 111 22 33 aramak", "akis": "record", "sorular": ["Ne?"]}), str)


def test_new_action_uses_the_types_of_the_one_it_resembles():
    """Tur listesi yeni kurulan islemi disarida birakmaz: benzedigi islemin her turu ona da aciktir (140)."""
    from app import actions, catalog
    from app.agent import listing_card, match, typebuild

    oneri = {"label": "Takas etmek", "akis": "listing", "sorular": ["Neyle takas edeceksin?"]}
    model = next(k for k in actions.models() if actions.is_listing(k))
    key, attrs = actionbuild.build({**oneri, "benzer": model})
    assert attrs["typed"] is True and attrs["like"] == model
    eski = dict(actions.current().proposed)
    try:
        assert actions.adopt(key, attrs)
        tur = next(t for t in catalog.current().types.values() if model in t.routes and t.item_words)
        assert tur.allows(key) and listing_card.item_type(key, tur.item_words[0]) == listing_card.item_type(model, tur.item_words[0])
        assert typebuild.routes_for(key) == typebuild.routes_for(model)
        assert "Satılık" not in match.listing_title(key, {"object": "telefon", "action": "takas"}, "")
    finally:
        actions.current().proposed.clear()
        actions.current().proposed.update(eski)
    # benzer yoksa, taninmiyorsa ya da belge akisindaysa islem butun turlere aciktir (141)
    for x in ({}, {"benzer": "yok_boyle"}, {"benzer": key}, {"benzer": model, "akis": "record"}):
        a = actionbuild.build({**oneri, **x})[1]
        assert "like" not in a and a["typed"] is True


def test_new_service_like_action_builds_service_types():
    from app import actions
    from app.agent import typebuild

    key, attrs = actionbuild.build({"label": "Keşif yaptırmak", "akis": "quote", "sorular": ["Nerede?"], "benzer": "get_service"})
    eski = dict(actions.current().proposed)
    try:
        assert actions.adopt(key, attrs) and typebuild.routes_for(key) is None
    finally:
        actions.current().proposed.clear()
        actions.current().proposed.update(eski)


def test_every_new_action_is_open_to_goods_and_services():
    """Sohbette kurulan her islem, hangi akista olursa olsun, bir urun ya da hizmet turune baglanabilir (141)."""
    from app import actions, catalog
    from app.agent import intents, listing_card, templates, typebuild

    eski = dict(actions.current().proposed)
    try:
        for akis in actionbuild.FLOWS:
            key, attrs = actionbuild.build({"label": f"Deneme {akis} işi", "akis": akis, "sorular": ["Ne için?"]})
            assert actions.adopt(key, attrs) and actions.is_typed(key) and catalog.open_action(key), akis
            assert all(t.allows(key) for t in catalog.current().types.values()), akis
            urun = next(t for t in catalog.current().types.values() if t.item_words and "sell_asset" in t.routes)
            assert listing_card.item_type(key, urun.item_words[0]) is not None
            assert intents.trade_for("kombi tamiri", key) is not None
            assert templates._scope(key, None) == [] and typebuild.routes_for(key) is None
        # konu islemin ya da belgenin kendi adi degilse nesneden; model soylediyse o
        assert intents._about({"matrix": {"object": "Deneme"}}, key) is None
        assert intents._about({"matrix": {"object": "kombi"}}, key) == "kombi"
        assert intents._about({"subject": "sponsorluk", "matrix": {"object": "kombi"}}, key) == "sponsorluk"
    finally:
        actions.current().proposed.clear()
        actions.current().proposed.update(eski)
    # turlerin adini yazdigi islemler birbirinden ayri kalir: satilan sey tamirciye baglanmaz
    assert not catalog.open_action("sell_asset") and not catalog.open_action("get_service")
