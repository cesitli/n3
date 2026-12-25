from app.agent.timeline import answer_text

CARD = {
    "components": [
        {"id": "renk", "type": "single_select", "label": "Renk", "options": [{"id": "k", "label": "Kırmızı"}]},
        {"id": "km", "type": "number", "label": "Kilometre"},
        {"id": "ok", "type": "confirm", "label": "Onay"},
    ]
}


def test_answer_text_uses_labels():
    t = answer_text(CARD, {"renk": {"state": "answered", "value": "k"}, "km": {"state": "answered", "value": 220000}}, "submit")
    assert t == "Renk: Kırmızı · Kilometre: 220.000"


def test_answer_text_states_and_confirm():
    assert answer_text(CARD, {"renk": {"state": "unknown"}}, "submit") == "Renk: Bilmiyorum"
    assert answer_text(CARD, {"renk": {"state": "other", "other_text": "Lacivert"}}, "submit") == "Renk: Lacivert"
    assert answer_text(CARD, {"ok": {"state": "answered", "value": True}}, "confirm") == "Onay: Onaylıyorum"


def test_answer_text_without_answers():
    assert answer_text(None, {}, "skip") == "Bu soruyu geçtim"
    assert answer_text(None, {}, "submit") == "Tamam"


def test_chosen_quote_reads_as_provider_and_price():
    card = {"components": [{"id": "pick", "type": "comparison", "label": "Önerim", "quotes": [
        {"id": "01a29fed-84e6-7ffc-9639-648b960e0a5b", "provider": "Ahmet Usta", "price": 1250}]}]}
    t = answer_text(card, {"pick": {"state": "answered", "value": "01a29fed-84e6-7ffc-9639-648b960e0a5b"}}, "confirm")
    assert "Ahmet Usta" in t and "1.250 TL" in t and "01a29fed" not in t
