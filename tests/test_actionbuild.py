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
    assert not actionbuild.runs_for_proposer("proposed", {"flow": "quote", "risk": "money"})
    assert not actionbuild.runs_for_proposer("archived", {"flow": "record", "risk": "normal"})


def test_model_nulls_do_not_throw_away_the_turn():
    """Model bos alanlari null yazabilir ("vazgec": null). Butun tur gecersiz sayilip yedek karta dusulmez."""
    from app.agent.intents import TurnOut

    t = TurnOut.model_validate({"reply": "Tamam.", "kind": "new_action", "vazgec": None, "care": None,
                                "ready": None, "facts": None, "suggestions": None, "card": None})
    assert (t.vazgec, t.care, t.ready, t.facts, t.suggestions, t.card) == (False, False, False, {}, [], None)
