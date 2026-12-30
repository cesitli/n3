"""Tekrar soru, dayanaksiz bilgi ve kayitlardan kurulan kartlar (veritabani istemez)."""
import pytest

from app import actions
from app.agent import settle, stored
from app.cards.validate import parse_model_draft


def _draft(*comps, **prefill):
    return parse_model_draft({"title": "Birkaç soru", "components": list(comps), "prefill": prefill,
                              "actions": [{"id": "next", "kind": "submit", "label": "Devam"}]})


def _pick(cid, label, *opts):
    return {"type": "single_select", "id": cid, "label": label, "options": [
        {"id": f"o{i}", "label": o} for i, o in enumerate(opts)]}


COLOR = _pick("renk", "Rengi ne?", "Siyah", "Beyaz", "Gri")
WHEN = _pick("zaman", "Ne zaman?", "Bugün", "Bu hafta", "Acelem yok")


@pytest.mark.parametrize("value,text,ok", [
    ("Siyah", "siyah telefonumu satıyorum", True),
    ("3+1", "3+1 dairemi kiralıyorum", True),
    ("3+1", "13+1 daire", False),
    ("Musluk", "musluğum damlatıyor", True),
    (85000, "85 bin km'de", True),
    (85000, "85.000 km", True),
    (85000, "2015 model", False),
    ("Samsung", "telefonumu satıyorum", False),
    ("Evet", "evet lazım", False),
    (True, "acil", False),
])
def test_value_is_known_only_if_the_user_wrote_it(value, text, ok):
    assert settle.backed(value, text) is ok


def test_model_claims_without_backing_stay_guesses():
    c = {"first_message": "Siyah telefonumu satmak istiyorum",
         "answers": [{"id": "hafiza", "label": "Hafıza", "value": "256 GB", "raw": "o2"}]}
    ok, no = settle.split_facts({"renk": "siyah", "marka": "Samsung", "hafiza": "256 GB"}, c)
    assert ok == {"renk": "siyah", "hafiza": "256 GB"} and no == {"marka": "Samsung"}


def test_said_answer_is_taken_and_invented_one_is_still_asked():
    brand = _pick("marka", "Markası ne?", "Samsung", "Apple")
    c = {"first_message": "Siyah telefonumu satmak istiyorum"}
    left, got = settle.settle(_draft(COLOR, brand, renk="o0", marka="o0"), c, "sell_asset", {})
    assert [x.id for x in left.components] == ["marka"] and left.prefill == {"marka": "o0"}   # yalniz on-dolgu
    assert got[0]["id"] == "renk" and got[0]["value"] == "Siyah" and got[0]["stated"] is True
    # ayni bilgi facts ile (etiketle ya da kimlikle) geldiyse de
    _, got = settle.settle(_draft(COLOR), c, "sell_asset", {"renk": "Siyah"})
    assert got[0]["raw"] == "o0"
    # ozeti duzelten kullanicida cumleden cevap alinmaz
    left, got = settle.settle(_draft(COLOR, renk="o0"), {**c, "redo": True}, "sell_asset", {})
    assert not got and left.components[0].id == "renk"


def test_money_needs_its_currency_in_the_text():
    price = {"type": "number", "id": "fiyat", "label": "Fiyatı?", "unit": "TL"}
    _, got = settle.settle(_draft(price, fiyat=2015), {"first_message": "2015 model arabamı satıyorum"}, "sell_asset", {})
    assert not got
    _, got = settle.settle(_draft(price, fiyat=5000), {"first_message": "telefonumu 5000 TL'ye satıyorum"}, "sell_asset", {})
    assert got[0]["raw"] == 5000


def test_question_is_not_repeated_in_other_words():
    d = _draft(WHEN)
    c = {"shown": settle.shown({}, d.components), "answers": []}
    again = _pick("vakit", "Zamanlaman nasıl?", "Bugün", "Bu hafta", "Acelem yok")
    assert settle.settle(_draft(again, COLOR), c, "get_service", {})[0].components[0].id == "renk"
    assert settle.settle(_draft(again), c, "get_service", {})[0] is None
    # secenekleri sayi olan iki ayri soru karismaz
    c = {"shown": settle.shown({}, _draft(_pick("oda", "Oda sayısı?", "1", "2", "3")).components)}
    assert settle.settle(_draft(_pick("banyo", "Banyo sayısı?", "1", "2", "3")), c, "rent", {})[0] is not None


def test_route_is_not_asked_when_already_known():
    q = _pick("islem", "Ne yapmak istiyorsun?", "Satmak", "Satın almak", "Tamir ettirmek")
    assert settle.settle(_draft(q), {}, "sell_asset", {})[0] is None
    assert settle.settle(_draft(q), {}, "unknown", {})[0] is not None


@pytest.mark.parametrize("text,place", [
    ("Samsun İlkadım'da boya", {"area_id": "Samsun", "district": "İlkadım"}),
    ("İlkadım'da boya", None),                          # il yazilmadi: sorulur, on-dolu gelir
    ("Samsun İlkadım'dan Atakum'a nakliye", None),      # guzergah, isin yeri degil
])
def test_only_a_full_place_replaces_the_question(text, place):
    assert settle.stated_place({"first_message": text}, exact=True) == place


# ---------------------------------------------------------------------------
# Kayitlardan kurulan kartlar
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,key", [
    ("Evimi boyatmak istiyorum", "get_service"), ("Arabamı satmak istiyorum", "sell_asset"),
    ("Abime hediye almak istiyorum", "buy"), ("Usta arıyorum", "get_service"), ("Yarın toplantı planla", "plan_event"),
    ("Nail art hizmeti veriyorum", "offer_booking"), ("Hizmet vermek", "offer_booking"),
    ("Randevu almak istiyorum", "booking"), ("kiralik ev ariyorum", "rent"), ("Merhaba", None)])
def test_action_is_guessed_from_the_dictionary(text, key):
    assert stored.guess(text) == key


def test_new_action_appears_without_code_change():
    base = actions.current()
    x = actions.make("fatura_kesmek", {"label": "Fatura kesmek", "side": "supply", "entry": ["chat"], "flow": "record",
                                       "steps": [{"id": "ask", "primitive": "advance", "confirm": "self"}], "order": 5})
    actions.set_current(actions.ActionSet({**base.items, x.key: x}, "db"))
    try:
        opts = stored.route_draft("Müşterime fatura kesmem lazım").components[0].options
        assert opts[0].label == "Fatura kesmek" and len(opts) <= 10 and {"offer_booking", "solve"} <= {o.id for o in opts}
        assert stored.guess("Müşterime fatura kesmem lazım") == "fatura_kesmek"
    finally:
        actions.set_current(None)


def test_route_card_is_built_from_active_actions():
    d = stored.route_draft("Nail art", "Nail art")
    c = d.components[0]
    assert d.title == "Nail art" and c.label == "Ne yapmak istiyorsun?" and c.decides and c.allow_other
    assert {o.id for o in c.options} == {x.key for x in actions.current().ordered() if "chat" in x.entry}
    assert next(o.label for o in c.options if o.id == "offer_booking") == "Hizmet ya da ürün sunmak"
    assert stored.route_draft("", must=True).components[0].allow_other is False
    assert stored.route_draft("Evimi boyatmak istiyorum").prefill == {"category": "get_service"}


def test_picked_reads_the_label_when_the_option_is_the_models():
    a = {"id": "amac", "decides": True, "raw": "hizmet_ver", "value": "Hizmet vermek"}
    assert stored.picked([a]) == "offer_booking"
    assert stored.picked([{**a, "decides": False}]) is None
    assert stored.picked([{"id": "category", "raw": "buy", "value": "Bir şey almak"}]) == "buy"


async def test_questions_come_from_what_other_users_answered(monkeypatch):
    from app.agent import options

    async def known(conn, c):
        return [{"id": "zaman", "soru": "Ne zaman?", "degerler": ["Bugün", "Bu hafta"]},
                {"id": "oda", "soru": "Kaç oda?", "degerler": ["2", "3"]},
                {"id": "tek", "soru": "Tek değerli?", "degerler": ["x"]}]
    monkeypatch.setattr(options, "known", known)
    d = await stored.question_draft(None, "get_service", {"answers": []})
    assert [c.id for c in d.components] == ["zaman", "oda"] and all(not c.required for c in d.components)
    # sorulmus olan yeniden gelmez; kayit bitince uydurulmaz, tek istege bagli kutu
    d = await stored.question_draft(None, "get_service", {"answers": [], "asked": ["zaman", "oda"]})
    assert [(c.type, c.id, c.required) for c in d.components] == [("text", "detail", False)]


def test_fixing_the_summary_shows_answers_taken_from_the_sentence():
    c = {"first_message": "Samsun İlkadım'da siyah kapı boyatacağım"}
    place = {"type": "location", "id": "konum", "label": "Nerede?"}
    _, got = settle.settle(_draft(COLOR, place, renk="o0"), c, "get_service", {})
    assert {a["value"] for a in got} == {"Siyah", "Samsun / İlkadım"}
    d = settle.reopen(_draft(WHEN), got)
    assert [x.id for x in d.components] == ["zaman", "renk", "konum"]
    assert d.prefill == {"renk": "o0", "konum": {"area_id": "Samsun", "district": "İlkadım"}}
    assert len(settle.reopen(_draft(COLOR, WHEN), got).components) == 3     # kartta olan ikinci kez eklenmez
