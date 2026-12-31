"""Is surerken yol degisimi ve modelsiz akis uctan uca (N3_TEST_ADMIN_URL)."""
import json

import pytest

from app.llm.base import LLMError, LLMResult
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


class Script:
    """Sirayla verilen sohbet turlari; diger cagrilar sahte saglayiciya gider."""
    name, tier = "scripted", 1

    def __init__(self, *turns):
        self.turns, self.fake, self.calls = list(turns), FakeProvider(), []

    async def complete_json(self, system, user, *, purpose):
        if purpose != "converse":
            return await self.fake.complete_json(system, user, purpose=purpose)
        self.calls.append(user)
        out = self.turns.pop(0)
        if out is None:
            raise LLMError("kapali")
        return LLMResult(text=json.dumps(out, ensure_ascii=False), provider="scripted", model="scripted")


@pytest.fixture
def script():
    from app.llm import client as llm

    def use(*turns):
        p = Script(*turns)
        llm.set_provider(p)
        return p
    yield use
    llm.set_provider(None)


def _card(*comps, **prefill):
    return {"title": "Birkaç soru", "components": list(comps), "prefill": prefill,
            "actions": [{"id": "next", "kind": "submit", "label": "Devam"}]}


def _pick(cid, label, *opts):
    return {"type": "single_select", "id": cid, "label": label, "required": True,
            "options": [{"id": f"o{i}", "label": o} for i, o in enumerate(opts)]}


ASK = {"reply": "Ne yapmak istersin?", "kind": "unclear", "object": "nail art", "goal_summary": "Nail art",
       "card": _card(_pick("amac", "Ne yapmak istiyorsun?", "Yaptırmak", "Bu işi yapıyorum", "Öğrenmek"))}
OFFER = {"reply": "Harika, sayfanı kuralım.", "kind": "offer_booking", "object": "nail art", "goal_summary": "Nail art sunmak",
         "offer": {"capabilities": ["booking"], "items": ["Kalıcı oje"]}, "card": None}


async def _answer(cl, card, answers):
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": answers})
    assert r.status_code == 200, r.text
    return r.json()


async def test_offering_found_mid_job_opens_the_page_setup(client, script):  # noqa: F811
    """Ekran goruntusundeki hata: "Nail art" -> "bu isi yapiyorum" cevabindan sonra kart yine en basa donuyordu."""
    script(ASK, ASK, OFFER)     # yalniz adini yazana sormadan once modele bir kez daha sorulur; model sorusunda israr ediyor
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Nail art"})).json()
    out = await _answer(cl, r["card"], {"amac": {"value": "o1"}})
    assert out["card"] is None and out["reply"] == OFFER["reply"]
    d = (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()
    assert d["phase"] == "setup"
    v = (await cl.get(f"/v1/jobs/{r['intent_id']}/booking")).json()
    assert "booking" in v["setup"]["capabilities"] and "Kalıcı oje" in {s["name"] for s in v["setup"]["services"]}


async def test_user_choice_opens_the_page_setup_without_the_model(client, script):  # noqa: F811
    p = script(None, None)
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Nail art"})).json()
    comp = r["card"]["components"][0]
    assert comp["id"] == "category" and "offer_booking" in {o["id"] for o in comp["options"]}
    n = len(p.calls)
    out = await _answer(cl, r["card"], {"category": {"value": "offer_booking"}})
    assert out["card"] is None and len(p.calls) == n
    assert (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()["phase"] == "setup"


async def test_card_answer_does_not_change_a_known_route(client, script):  # noqa: F811
    service = {"reply": "Bakalım.", "kind": "get_service", "object": "nail art", "goal_summary": "Nail art yaptırmak",
               "card": _card(_pick("tasarim", "Hangi tasarım?", "Sade", "Desenli"))}
    more = {**service, "card": _card(_pick("uzunluk", "Tırnak uzunluğu?", "Kısa", "Orta"))}
    p = script(service, OFFER, more)
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Nail art yaptırmak istiyorum"})).json()
    out = await _answer(cl, r["card"], {"tasarim": {"value": "o0"}})
    assert out["card"]["components"][0]["id"] == "uzunluk" and "kind get_service olmali" in p.calls[-1]


async def test_repeated_question_is_returned_to_the_model_once(client, script):  # noqa: F811
    first = {"reply": "Bakalım.", "kind": "buy", "object": "telefon", "goal_summary": "Telefon almak",
             "card": _card(_pick("marka", "Hangi marka?", "Apple", "Samsung", "Xiaomi"))}
    again = {**first, "card": _card(_pick("tercih", "Marka tercihin?", "Samsung", "Apple", "Xiaomi"))}
    p = script(first, again, again)
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Telefon almak istiyorum"})).json()
    out = await _answer(cl, r["card"], {"marka": {"value": "o0"}})
    assert "zaten cevaplandi" in p.calls[-1] and len(p.calls) == 3
    assert out["card"]["title"] == "Özet: doğru mu?"     # yeni soru yok: ozete gecilir


async def test_invented_fact_is_asked_and_not_sent_back_as_known(client, script):  # noqa: F811
    first = {"reply": "Bakalım.", "kind": "buy", "object": "telefon", "goal_summary": "Telefon almak",
             "facts": {"renk": "Siyah", "marka": "Apple"},
             "card": _card(_pick("renk", "Rengi?", "Siyah", "Beyaz"), _pick("marka", "Markası?", "Apple", "Samsung"),
                           renk="o0", marka="o0")}
    done = {**first, "ready": True, "card": None, "facts": {}}
    p = script(first, done)
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Siyah telefon almak istiyorum"})).json()
    assert [c["id"] for c in r["card"]["components"]] == ["marka"] and r["card"]["prefill"] == {"marka": "o0"}
    out = await _answer(cl, r["card"], {"marka": {"value": "o1"}})
    ctx = json.loads(p.calls[-1])
    assert ctx["bilinenler"] == {"renk": "Siyah"} and {a["cevap"] for a in ctx["cevaplar"]} == {"Siyah", "Samsung"}
    rows = next(c for c in out["card"]["components"] if c["type"] == "confirm")["summary_fields"]
    assert {x["value"] for x in rows} == {"Siyah", "Samsung"}


async def test_skipping_everything_without_a_model_still_moves_on(client, script):  # noqa: F811
    script(*[None] * 8)
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Telefon satın almak istiyorum"})).json()
    out = await _answer(cl, r["card"], {})
    assert out["card"]["title"] == "Özet: doğru mu?"
