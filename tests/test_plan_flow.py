"""Planlama akisi (032), benzer yarim is, bos taslaklar ve bolmede kopya is.

Ilk kisim veritabani istemez; ikinci kisim N3_TEST_ADMIN_URL ile uctan uca calisir.
"""
import json
from pathlib import Path

import psycopg
import pytest

from app import actions
from app.agent import intents, jobs, journeys, prompts, split
from app.agent.jobs import similar_titles
from app.cards.validate import fallback_draft
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Sozluk ve cekirdek kurallari (veritabani yok)
# ---------------------------------------------------------------------------
def test_plan_is_a_route_from_data_not_a_commercial_one():
    assert "plan_event" in journeys.routes()
    assert actions.is_plan("plan_event") and not actions.is_plan("get_service")
    assert not actions.is_listing("plan_event") and not actions.is_local("plan_event")
    assert [q["label"] for q in actions.questions("plan_event")] == ["Kimlerle?", "Saat kaçta?", "Mekân / seçenekler ne?"]
    assert actions.questions("get_service") == []
    assert actions.close_outcome("plan_event") == "plan_made"
    j = journeys.journey_for("plan_event")
    assert j.key == "plan_event" and "teklif" not in j.confirm_label.lower()


def test_new_plan_action_is_data_only():
    """Ikinci bir planlama islemi yalniz veriyle eklenir: sorular ve plan adimlari kendi kaydindan gelir."""
    oylama = {"key": "oylama", "label": "Oylama yapmak", "side": "demand", "entry": ["chat"], "flow": "plan",
              "hint": "bir konuda grupla oylama yapmak.",
              "steps": [{"id": "konu", "primitive": "advance", "confirm": "self", "label": "Neyi oyluyoruz?"},
                        {"id": "kapat", "primitive": "advance", "confirm": "both", "label": "Sonucu ilan et"}],
              "outcomes": ["plan_made", "gave_up"], "risk": "normal", "order": 66}
    data = json.loads(actions.SEED_PATH.read_text(encoding="utf-8"))["actions"] + [oylama]
    actions.set_current(actions.build([(d["key"], {k: v for k, v in d.items() if k != "key"}) for d in data], "db"))
    try:
        assert "oylama" in journeys.routes() and actions.is_plan("oylama")
        assert journeys.journey_for("oylama").key == "plan_event"   # metni yok: akisinin metni
        labels = [s["label"] for s in jobs.plan_steps("collect", 0, 0, "oylama")]
        assert labels == ["İsteğini anladım", "Neyi oyluyoruz?", "Sonucu ilan et"]
    finally:
        actions.set_current(None)


def test_plan_steps_have_no_quote_or_listing_step():
    steps = jobs.plan_steps("collect", 0, 0, "plan_event", answered={"who"})
    labels = [s["label"] for s in steps]
    assert labels == ["İsteğini anladım", "Kimlerle?", "Saat kaçta?", "Mekân / seçenekler ne?", "Planı onayla ve paylaş"]
    assert [s["status"] for s in steps] == ["done", "done", "now", "next", "next"]
    assert not any("teklif" in x.lower() or "ilan" in x.lower() for x in labels)
    conf = jobs.plan_steps("confirm", 0, 0, "plan_event")
    assert [s["status"] for s in conf][-1] == "now" and all(s["status"] == "done" for s in conf[:-1])
    assert jobs.status_line("collect", 0, 0, route="plan_event") == "Planı birlikte kuruyoruz."


def test_model_sees_questions_and_plan_rules():
    system = prompts.converse_system()
    assert "- plan_event:" in system and "plan_event" in system.split('"kind": "<', 1)[1].split(">", 1)[0]
    assert "adimlar" in system and "ticari talep degildir" in system
    first = intents._model_context(None, "Bu akşam iş yemeği", None)
    assert first["adimlar"]["plan_event"][0] == {"id": "who", "soru": "Kimlerle?"}
    later = intents._model_context({"kind": "plan_event", "constraints": {}}, "x", None)
    assert list(later["adimlar"]) == ["plan_event"]
    assert "adimlar" not in intents._model_context({"kind": "get_service", "constraints": {}}, "x", None)
    sp = split.split_system()
    assert "plan_event" in sp and "<YOLLAR>" not in sp and "<ISLEMLER>" not in sp


def test_fallback_for_plan_never_offers_commercial_categories():
    d = intents._steps_draft("plan_event", [{"id": "who", "value": "İş arkadaşları"}])
    assert d is not None and d.components[0].id == "when" and d.title == "Saat kaçta?"
    assert intents._steps_draft("plan_event", [{"id": q["id"]} for q in actions.questions("plan_event")]) is None
    assert intents._steps_draft("get_service", []) is None
    # genel yedek kartta da plan secilebilir (sozlukten)
    opts = [o.id for o in fallback_draft("x", more=intents._fallback_options()).components[0].options]
    assert "plan_event" in opts


async def test_fake_model_asks_plan_questions_by_id():
    ctx = intents._model_context(None, "Bu akşam iş yemeği", None)
    out = json.loads((await FakeProvider().complete_json("", json.dumps(ctx), purpose="converse")).text)
    assert out["kind"] == "plan_event" and out["card"]["components"][0]["id"] == "who"


def test_similar_titles():
    assert similar_titles("Bu akşam iş yemeği", "bu aksam is yemegi.")
    assert similar_titles("Arkadaşlarla yarın akşam takılmak", "arkadaşlarımla yarın akşam takılacağım")
    assert similar_titles("Evimi boyatmak istiyorum", "Evimi boyatmak")
    assert not similar_titles("Bu akşam iş yemeği", "Yarın akşam iş yemeği")   # baska gun, baska is
    assert not similar_titles("Telefon almak", "Telefon satmak")
    assert not similar_titles("Klima", "Klimam soğutmuyor")


def test_multi_reply_mentions_reused_jobs():
    out = {"items": [{"intent_id": "1", "title": "Bu akşam iş yemeği", "role": "isletme", "existing": True},
                     {"intent_id": "2", "title": "Kombi tamiri", "role": "kisisel"}],
           "pending": [], "roles": [{"key": "isletme", "label": "İşletme"}, {"key": "kisisel", "label": "Kişisel"}]}
    r = split.multi_reply(out)
    assert "1 tanesini açtım: Kişisel 1." in r and "zaten yarım duruyordu" in r and "İşletme 1" not in r


def test_migrations_know_plan_flow():
    m31 = (ROOT / "db/migrations/031_actions.sql").read_text(encoding="utf-8")
    assert "NOT IN ('quote', 'listing', 'plan', 'page_setup')" in m31
    assert "plan_made" in (ROOT / "db/migrations/030_outcomes.sql").read_text(encoding="utf-8")
    m32 = (ROOT / "db/migrations/032_plan_flow.sql").read_text(encoding="utf-8")
    assert "\\ir 030_outcomes.sql" in m32 and "\\ir 031_actions.sql" in m32


# ---------------------------------------------------------------------------
# Uctan uca
# ---------------------------------------------------------------------------
async def _answer(cl, card, answers, action="submit"):
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": action, "answers": answers})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_plan_flow_closes_with_plan_without_quotes(client):  # noqa: F811
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND name = 'plan_made'").fetchone():
            pytest.skip("032_plan_flow.sql yuklu degil")
    from app.db.pool import anon_tx
    async with anon_tx() as conn:
        await actions.refresh(conn)
    try:
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})).json()
        iid, card = r["intent_id"], r["card"]
        assert card["components"][0]["id"] == "who"
        d = (await cl.get(f"/v1/jobs/{iid}")).json()
        assert d["route"] == "plan_event" and d["planning"] is True
        assert not any("teklif" in s["label"].lower() for s in d["plan"])
        for _ in range(3):   # Kimlerle? Saat kacta? Mekan?
            card = (await _answer(cl, card, {card["components"][0]["id"]: {"value": "a"}}))["card"]
        assert card["title"] == "Özet: doğru mu?"
        assert "teklif" not in json.dumps(card["components"], ensure_ascii=False).lower().replace("teklif istenmez", "")
        done = await _answer(cl, card, {"ok": {"value": True}}, action="confirm")
        assert done["card"] is None and done["result"]["outcome"] == "plan_made"
        assert done["result"]["plan"]["title"] == "Bu akşam iş yemeği" and len(done["result"]["plan"]["lines"]) == 3
        with psycopg.connect(ADMIN, autocommit=True) as c:
            st, n = c.execute("""SELECT state, (SELECT count(*) FROM core.events e WHERE e.intent_id = i.id
                                                   AND e.kind IN ('quote_request_created', 'magic_link_created'))
                                   FROM core.intents i WHERE id = %s""", (iid,)).fetchone()
        assert st == "closed" and n == 0
        # live ekran: eslesme / ilan onizlemesi kurulmaz
        assert (await cl.get(f"/v1/jobs/{iid}")).status_code == 404
    finally:
        actions.set_current(None)


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_similar_open_job_is_offered_not_duplicated(client):  # noqa: F811
    cl = await _guest(client)
    first = (await cl.post("/v1/chat", json={"message": "Arkadaşlarla yarın akşam takılmak"})).json()["intent_id"]
    r = (await cl.post("/v1/chat", json={"message": "arkadaşlarımla yarın akşam takılacağım"})).json()
    assert r["intent_id"] is None and r["resume"]["intent_id"] == first
    assert "Devam eden “Arkadaşlarla yarın akşam takılmak” işin var" in r["reply"]
    assert len((await cl.get("/v1/jobs")).json()["jobs"]) == 1
    # kullanici bilerek yeni is isterse acilir
    r = (await cl.post("/v1/chat", json={"message": "arkadaşlarımla yarın akşam takılacağım", "new": True})).json()
    assert r["intent_id"] and r["intent_id"] != first


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_empty_drafts_leave_the_main_list(client):  # noqa: F811
    cl = await _guest(client)
    empty = (await cl.post("/v1/chat", json={"message": "Klimam soğutmuyor"})).json()
    busy = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()
    await _answer(cl, busy["card"], {"urgency": {"value": "today"}, "area": {"value": {"area_id": "Samsun", "district": "Atakum", "radius": 5}}})
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET session_replication_role = replica")   # updated_at tetikleyicisi calismasin
        c.execute("UPDATE core.intents SET updated_at = now() - interval '2 hours' WHERE id = ANY(%s)",
                  ([empty["intent_id"], busy["intent_id"]],))
    live = {j["intent_id"] for j in (await cl.get("/v1/jobs")).json()["jobs"]}
    arch = {j["intent_id"] for j in (await cl.get("/v1/jobs?archived=true")).json()["jobs"]}
    assert busy["intent_id"] in live and empty["intent_id"] in arch and empty["intent_id"] not in live
