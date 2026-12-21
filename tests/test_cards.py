"""Kart sozlesmesi birim testleri (veritabani gerekmez)."""
import copy
from datetime import timedelta
from uuid import uuid4

import pytest

from app.cards.schema import CardAnswer, Provenance
from app.cards.validate import (AnswerInvalid, CardInvalid, build_envelope, fallback_draft,
                                parse_model_draft, validate_answers)

GOOD = {
    "title": "BMW'nizi nasıl satmak istersiniz?",
    "prefill": {"brand": "BMW"},
    "components": [
        {"type": "single_select", "id": "brand", "label": "Marka", "required": True,
         "options": [{"id": "bmw", "label": "BMW"}]},
        {"type": "single_select", "id": "route", "label": "Nasıl ilerleyelim?", "required": True,
         "options": [{"id": "quotes", "label": "Galerilerden hızlı teklif al"},
                     {"id": "listing", "label": "İlan yayınla"}]},
        {"type": "range", "id": "km", "label": "Kilometre", "min": 0, "max": 400000, "step": 10000, "unit": "km"},
        {"type": "text", "id": "note", "label": "Not", "required": False},
    ],
    "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
}


def _bad(mut):
    d = copy.deepcopy(GOOD)
    mut(d)
    with pytest.raises(CardInvalid):
        parse_model_draft(d)


def test_good_card_parses():
    assert parse_model_draft(GOOD).title.startswith("BMW")


def test_unknown_component_type_rejected():
    _bad(lambda d: d["components"].append({"type": "iframe", "id": "x", "label": "x"}))


def test_unknown_field_rejected():
    _bad(lambda d: d["components"][0].update({"onclick": "x"}))


def test_url_and_html_rejected():
    _bad(lambda d: d.update(title="Bakın https://kotu.example"))
    _bad(lambda d: d["components"][1]["options"][0].update(label="<script>x</script>"))


def test_two_text_fields_rejected():
    _bad(lambda d: d["components"].append({"type": "text", "id": "note2", "label": "Ek"}))


def test_required_text_rejected():
    from pydantic import ValidationError

    from app.cards.schema import ModelCardDraft

    d = copy.deepcopy(GOOD)
    d["components"][3].update(required=True)
    with pytest.raises(ValidationError):
        ModelCardDraft.model_validate(d)          # sozlesme: serbest metin zorunlu olamaz
    assert parse_model_draft(d).components[3].required is False   # modelin karti duzeltilir, yedege dusmez


def test_too_many_questions_rejected():
    def m(d):
        for i in range(3):
            d["components"].append({"type": "number", "id": f"n{i}", "label": "Sayı"})
    _bad(m)


def test_duplicate_ids_rejected():
    _bad(lambda d: d["components"][1].update(id="brand"))


def test_model_cannot_emit_core_only_components():
    _bad(lambda d: d["components"].append(
        {"type": "confirm", "id": "ok", "label": "Onay", "consequence": "x", "summary_fields": []}))


def test_prefill_must_reference_component():
    _bad(lambda d: d["prefill"].update(year=2018))


def test_too_many_options_rejected():
    _bad(lambda d: d["components"][1].update(options=[{"id": f"o{i}", "label": str(i)} for i in range(9)]))


def test_fallback_card_is_valid():
    assert fallback_draft().components[0].type == "single_select"


def _env():
    return build_envelope(parse_model_draft(GOOD), intent_id=uuid4(), audience="requester",
                          role_scope="personal", provenance=Provenance(source="model"), ttl=timedelta(hours=1))


def test_answers_validated_against_card():
    card = _env()
    ok = CardAnswer.model_validate({"card_id": str(card.card_id), "answers": {
        "brand": {"value": "bmw"}, "route": {"state": "unknown"},
        "km": {"value": {"from": 100000, "to": 150000}}, "note": {"value": "hasar yok"}}})
    out = validate_answers(card, ok)
    assert out["route"]["state"] == "unknown"

    for bad in [
        {"brand": {"value": "audi"}, "route": {"value": "quotes"}},           # gecersiz secenek
        {"brand": {"value": "bmw"}, "route": {"value": "quotes"}, "km": {"value": {"from": 5, "to": 999999}}},
        {"brand": {"value": "bmw"}},                                          # zorunlu eksik
        {"brand": {"value": "bmw"}, "route": {"value": "quotes"}, "zzz": {"value": 1}},  # bilinmeyen alan
        {"brand": {"value": "bmw"}, "route": {"value": "quotes"}, "note": {"value": "x" * 281}},
    ]:
        with pytest.raises(AnswerInvalid):
            validate_answers(card, CardAnswer.model_validate({"card_id": str(card.card_id), "answers": bad}))


def test_answer_for_other_card_rejected():
    card = _env()
    with pytest.raises(AnswerInvalid):
        validate_answers(card, CardAnswer.model_validate({"card_id": str(uuid4()), "answers": {}}))


def test_fallback_preselects_category_from_message():
    from app.cards.validate import guess_category
    assert guess_category("Evimi boyatmak istiyorum") == "get_service"
    assert guess_category("Arabamı satmak istiyorum") == "sell"
    assert guess_category("Abime hediye almak istiyorum") == "buy"
    assert guess_category("Merhaba") is None
    assert fallback_draft("Evimi boyatmak istiyorum").prefill == {"category": "get_service"}
    assert fallback_draft().prefill == {}


def test_page_assets_are_versioned():
    from app.version import RUNNING_COMMIT
    from app.web import page
    html = page("index.html").body.decode()
    assert f'/static/chat.js?v={RUNNING_COMMIT}"' in html and f'/static/style.css?v={RUNNING_COMMIT}"' in html
