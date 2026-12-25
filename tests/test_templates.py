"""Sablon sorularinin denetimi ve bicimi (veritabani istemez)."""
import pytest

from app import actions
from app.agent import stored, templates
from app.agent.templates import Item
from app.cards.validate import parse_model_draft


def _draft(*comps, **prefill):
    return parse_model_draft({"title": "Birkaç soru", "components": list(comps), "prefill": prefill,
                              "actions": [{"id": "next", "kind": "submit", "label": "Devam"}]})


def _pick(cid, label, *opts):
    return {"type": "single_select", "id": cid, "label": label, "options": [
        {"id": f"o{i}", "label": o} for i, o in enumerate(opts)]}


def _text(cid, label):
    return {"type": "text", "id": cid, "label": label}


@pytest.mark.parametrize("label,bad", [
    ("Telefon numaran nedir?", True), ("Adın soyadın?", True), ("Ad soyad", True), ("T.C. kimlik numaran?", True),
    ("Açık adresin?", True), ("Kronik hastalığın var mı?", True), ("Hangi ilaçları kullanıyorsun?", True),
    ("Telefonun modeli ne?", False), ("Kaç oda?", False), ("Dış cephe mi?", False), ("Evde kedi var mı?", False)])
def test_personal_and_sensitive_questions_are_removed(label, bad):
    left = templates.guard(_draft(_text("soru", label)), "get_service", None)
    assert (left is None) is bad


def test_only_the_bad_question_leaves_the_card():
    d = templates.guard(_draft(_text("tel", "Telefon numaran?"), _pick("oda", "Kaç oda?", "2", "3"), tel="x", oda="o0"),
                        "get_service", None)
    assert [x.id for x in d.components] == ["oda"] and d.prefill == {"oda": "o0"}


@pytest.mark.parametrize("comp,want", [
    (_pick("butce", "Bütçen ne kadar?", "Az", "Çok"), "money"), (_pick("aralik", "Hangi aralık?", "500TL altı", "Üstü"), "money"),
    (_pick("x", "Aralık?", "₺500", "₺900"), "money"), ({"type": "number", "id": "n", "label": "Ne düşünüyorsun?", "unit": "TL"}, "money"),
    (_pick("tapu", "Tapu durumu?", "Kat mülkiyeti", "Hisseli"), "legal"), (_pick("oda", "Kaç oda?", "2", "3"), None),
    (_pick("mutlu", "Mutlu musun?", "Evet", "Hayır"), None)])
def test_money_and_legal_questions_wait_for_an_admin(comp, want):
    assert templates.hold(_draft(comp).components[0]) == want


def test_observation_has_no_answer_and_no_personal_question():
    d = _draft(_pick("renk", "Rengi ne?", "Siyah", "Beyaz", "Diğer"), _text("tel", "Telefon numaran?"),
               _pick("butce", "Bütçen?", "Az", "Çok"))
    rows = templates.items_of(d.components, {"renk": {"state": "answered", "value": "o0"},
                                             "butce": {"state": "skipped"}}, "buy", None)
    assert [(r["field"], r["answered"], r.get("hold")) for r in rows] == [("renk", True, None), ("butce", False, "money")]
    assert rows[0]["comp"] == {"type": "single_select", "options": ["Siyah", "Beyaz"]}
    assert "o0" not in str(rows)


def test_route_question_and_location_never_enter_a_template():
    d = _draft({**_pick("amac", "Ne yapmak istiyorsun?", "Satmak", "Almak"), "decides": True},
               {"type": "location", "id": "yer", "label": "Nerede?"})
    assert templates.items_of(d.components, {}, "buy", None) == []


def test_actions_own_questions_only_count_usage():
    rows = templates.items_of(_draft(_text("who", "Kimlerle?")).components, {}, "plan_event", None)
    assert rows[0]["catalog"] is True and "hold" not in rows[0]


def test_canon_gives_the_template_id_to_the_same_question():
    items = [Item("zaman", "Ne zaman?", {"type": "single_select", "options": ["Bugün"]}, "active", "model", False)]
    d = templates.canon(_draft(_pick("vakit", "Ne zaman?", "Bugün", "Yarın"), vakit="o0"), items)
    assert d.components[0].id == "zaman" and d.prefill == {"zaman": "o0"}


def test_learned_values_come_first_and_rare_questions_are_left_out():
    items = [Item("renk", "Rengi ne?", {"type": "single_select", "options": ["Siyah", "Beyaz"]}, "active", "model", False),
             Item("not_", "Notun?", {"type": "text", "max_len": 80}, "active", "model", True)]
    qs = templates.for_model(items, {}, "buy", [{"id": "renk", "soru": "Rengi ne?", "degerler": ["Mor", "beyaz"]}])
    assert qs == [{"id": "renk", "soru": "Rengi ne?", "tur": "single_select", "secenekler": ["Mor", "beyaz", "Siyah"]}]
    assert templates.for_model(items, {"asked": ["renk"]}, "buy", []) == []


async def test_card_without_a_model_is_built_from_the_template(monkeypatch):
    from app.agent import options

    async def known(conn, c):
        return []
    monkeypatch.setattr(options, "known", known)
    items = [Item("a", "Birinci?", {"type": "text", "max_len": 80}, "active", "model", False),
             Item("b", "İkinci?", {"type": "text", "max_len": 80}, "active", "model", False),
             Item("c", "Üçüncü?", {"type": "multi_select", "options": ["x", "y"]}, "active", "admin", False)]
    d = await stored.question_draft(None, "get_service", {"answers": []}, items)
    assert [x.id for x in d.components] == ["a", "c"]    # kartta en cok bir yazi alani


def test_scope_needs_a_type_only_for_typed_actions():
    assert templates._scope("buy", None) is None and templates._scope("plan_event", None) == []
    assert templates._scope("yok_boyle", None) is None and actions.is_typed("buy")
    assert templates._scope("sell_asset", "konut")[0] == "konut"


def _item(cid, label, *opts, status="active", source="model"):
    return Item(cid, label, {"type": "single_select", "options": list(opts)}, status, source, False)


def test_closed_question_leaves_the_card_by_id_or_text():
    items = [_item("oda", "Kaç oda?", "2", "3", status="archived")]
    d = templates.drop(_draft(_pick("oda", "Oda sayısı?", "2", "3"), _pick("x", "Kaç oda?", "2", "3"), _pick("renk", "Rengi ne?", "Mavi", "Gri")),
                       items, "get_service")
    assert [x.id for x in d.components] == ["renk"]
    assert templates.drop(_draft(_pick("oda", "Kaç oda?", "2", "3")), items, "get_service") is None
    assert templates.skip(items) == {"oda"} and templates.components(items, {}, "get_service", []) == []
    # ayni kimlik baska bir acik sorudaysa o soru kalir
    assert templates.skip([*items, _item("oda", "Oda sayısı?", "2", "3")]) == set()


def test_admin_question_is_asked_as_written_and_keeps_the_matching_guess():
    items = [_item("renk", "Rengi ne?", "Mavi", "Kırmızı", source="admin")]
    ask = lambda v: templates.canon(_draft(_pick("ton", "Rengi ne?", "Gri", "Kırmızı"), ton=v), items)  # noqa: E731
    d = ask("o1")
    assert d.components[0].id == "renk" and [o.label for o in d.components[0].options][:2] == ["Mavi", "Kırmızı"]
    assert d.prefill == {"renk": d.components[0].options[1].id}
    assert ask("o0").prefill == {}
