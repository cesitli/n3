"""Modelin kartindaki bicim hatalari anlam degismeden duzeltilir; kart yedek yola dusmez (validate.mend_draft)."""
from app.cards.validate import parse_model_draft


def test_bad_ids_and_required_text_are_mended():
    d = parse_model_draft({
        "title": "Fatura bilgileri",
        "prefill": {"KDV": "KDV_%20"},
        "components": [
            {"type": "text", "id": "kime", "label": "Kime kesilecek?", "required": True, "max_len": 120},
            {"type": "single_select", "id": "KDV", "label": "KDV oranı?", "required": True, "allow_other": False,
             "options": [{"id": "KDV_%20", "label": "%20"}, {"id": "Hizmet bedeli", "label": "Hizmet"},
                         {"id": "%1", "label": "%1"}, {"id": "ok", "label": "Yok"}]}],
        "actions": [{"id": "next", "kind": "submit", "label": "Devam"}]})
    text, sel = d.components
    assert text.required is False
    assert sel.id == "kdv" and [o.id for o in sel.options] == ["kdv_20", "hizmet_bedeli", "s_1", "ok"]
    assert [o.label for o in sel.options] == ["%20", "Hizmet", "%1", "Yok"]
    assert d.prefill == {"kdv": "kdv_20"}
