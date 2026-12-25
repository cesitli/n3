"""Soruya cevap (Sozlesmeler 1.11): her niyet bir karsilik bulur; soru is acmaz, kayittan sorulan kayittan cevaplanir."""
import json

import psycopg
import pytest

from app import legal
from app.agent import answers, navigate, prompts
from app.agent.intents import TurnOut
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401
from tests.test_places_db import places  # noqa: F401

db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def test_every_public_page_is_reachable_by_name():
    for key, p in legal.PAGES.items():
        assert navigate.page_of(p["short"]) == key and navigate.page_of(p["title"].upper()) == key, key
        assert key in prompts.CONVERSE_SYSTEM
    for t in ("işlerim", "evimi satmak istiyorum", "merhaba", ""):
        assert navigate.page_of(t) is None, t


def test_sources_in_prompt_come_from_the_registry():
    assert "<KAYNAKLAR>" not in prompts.CONVERSE_SYSTEM and "<OKU>" not in prompts.CONVERSE_SYSTEM
    for k in answers.SOURCES:
        assert f'"kaynak": "{k}"' in prompts.CONVERSE_SYSTEM


def test_one_bad_chip_or_long_answer_does_not_lose_the_turn():
    out = TurnOut.model_validate({"kind": "answer", "reply": "**Kısaca:** " + "a" * 1200, "oku": ["bozuk", {"kaynak": "platform"}],
                                  "suggestions": ["Tamam", "x" * 90, "", 5, "Bana usta bul"]})
    assert out.suggestions == ["Tamam", "Bana usta bul"] and out.oku == [{"kaynak": "platform"}]
    assert out.reply.startswith("Kısaca: ") and len(out.reply) > 1200


def test_model_price_guess_is_not_shown():
    guess = "Boya işi iki gün sürer. Ortalama 15.000 TL tutar. Duvarın durumu etkiler."
    r = answers.sourced(guess, "", "evimi boyatmak ne kadar")
    assert "15.000" not in r and "iki gün" in r and "Duvarın" in r and answers.NO_PRICE in r
    assert answers.sourced(guess, json.dumps({"price": "15.000 TL"}), "ne kadar") == guess       # kayitta yaziyor
    calc = "Yeni kiran 18.750 TL olur."
    assert answers.sourced(calc, "", "kiram 15000, yüzde 25 artarsa kaç olur") == calc            # kendi sayisiyla hesap
    assert "18.750" not in answers.sourced(calc, "", "2026 yılında kiram kaç olur")               # yil, hesap sayisi degildir


def _counts(c, owner_like="chat_reply"):
    return c.execute("SELECT count(*) FROM core.events WHERE kind = %s", (owner_like,)).fetchone()[0]


@db
async def test_site_page_name_is_answered_with_its_content(client):  # noqa: F811
    cl = await _guest(client)
    for msg, key in (("hakkımızda", "hakkimizda"), ("İletişim", "iletisim")):
        r = (await cl.post("/v1/chat", json={"message": msg})).json()
        assert r["intent_id"] is None and r["card"] is None
        assert len(r["reply"]) > 80 and "açıyorum" not in r["reply"]                 # sayfanin kendi metni
        assert [b["href"] for b in r["screen"]["blocks"]] == ["/" + key]
    assert (await cl.get("/v1/jobs")).json()["jobs"] == []


@db
async def test_question_is_answered_without_a_job(client):  # noqa: F811
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Neden duvar kabarır?"})).json()
    assert r["intent_id"] is None and r["card"] is None and r["reply"] and r["suggestions"]
    r = (await cl.post("/v1/chat", json={"message": "İlan vermek ücretli mi?", "talk": 1})).json()
    assert r["intent_id"] is None and "ücret" in r["reply"]                          # islem kaydindan
    assert (await cl.get("/v1/jobs")).json()["jobs"] == []
    with psycopg.connect(ADMIN) as c:   # okuma kayitli araclarla yapilir
        assert c.execute("SELECT count(*) FROM core.events WHERE kind = 'tool_called' AND payload ->> 'tool' = 'platform_info'").fetchone()[0]


@db
async def test_question_inside_a_job_keeps_the_job_and_its_card(client):  # noqa: F811
    cl = await _guest(client)
    job = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()
    iid, card = job["intent_id"], job["card"]["card_id"]
    before = (await cl.get(f"/v1/jobs/{iid}")).json()
    for msg in ("Bu ücretli mi?", "hakkımızda", "Neden astar atılır?"):
        r = (await cl.post("/v1/chat", json={"message": msg, "intent_id": iid})).json()
        assert r["intent_id"] == iid and r["card"] is None and r["reply"], msg
    after = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert after["card"]["card_id"] == card and after["title"] == before["title"]
    talk = [x["text"] for x in (await cl.get(f"/v1/jobs/{iid}/timeline")).json()["items"]]
    assert "Neden astar atılır?" in talk and sum("ücret" in x for x in talk) > 1      # soru da cevap da isin sohbetinde durur
    r = await cl.post("/v1/cards/answer", json={"card_id": card, "answers": {
        "urgency": {"value": "this_week"}, "area": {"value": {"area_id": "Samsun", "district": "Atakum", "radius": 25}}}})
    assert r.status_code == 200 and r.json()["card"], r.text                          # is kaldigi yerden surer


@db
async def test_who_is_there_lists_the_guide(client, places):  # noqa: F811
    cl = await _guest(client)
    from app.db.pool import owner_tx
    from app.tools.registry import ToolContext, run_tool

    iid = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    with psycopg.connect(ADMIN) as c:
        me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
    async with owner_tx(me) as conn:
        ctx = ToolContext(conn=conn, owner_id=me, role_edge_id=None, intent_id=None, actor="agent")
        got = await run_tool(ctx, "market_lookup", {"ne": "boyacı", "il": "Samsun"})
        same = await run_tool(ctx, "market_lookup", {"ne": "Samsun boyacı"})
        none = await run_tool(ctx, "market_lookup", {"ne": "boyacı"})
    assert same.data["rehber"] == got.data["rehber"]
    guide = next(b for b in got.blocks if b["type"] == "guide")
    assert places["t-1"] in {i["place"] for i in guide["items"]}
    assert "+90" not in json.dumps(got.data)                                          # telefon modele gitmez
    assert "il yazılmadı" in none.data["rehber"]


@db
async def test_own_records_are_only_mine(client):  # noqa: F811
    cl = await _guest(client)
    await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    r = (await cl.post("/v1/chat", json={"message": "Teklif geldi mi?"})).json()
    assert r["intent_id"] is None and "boyatmak" in r["reply"]
    assert any(b["type"] == "links" and b["items"] for b in r["screen"]["blocks"])
    cl.cookies.clear()
    other = await _guest(client)
    r = (await other.post("/v1/chat", json={"message": "Teklif geldi mi?"})).json()
    assert "boyatmak" not in r["reply"] and not r["screen"]


@db
async def test_page_is_still_answered_when_the_model_is_silent(client, monkeypatch):  # noqa: F811
    cl = await _guest(client)

    async def silent(*a, **k):
        return None, "kapali"
    monkeypatch.setattr(answers, "call_json", silent)
    r = (await cl.post("/v1/chat", json={"message": "iletişim"})).json()
    assert r["reply"] == legal.PAGES["iletisim"]["description"] and r["screen"]["blocks"][0]["href"] == "/iletisim"


def test_vague_message_without_an_object_opens_no_job():
    """Ortada nesne yoksa kart sorulmaz: kartin secenekleri sohbette oneri olur."""
    from types import SimpleNamespace as N

    from app.agent.intents import Turn, _no_intent, _offered

    card = N(components=[N(options=[N(label="Bir şey satmak"), N(label="Usta bulmak")])])
    turn = Turn(out=TurnOut(reply="Sorun değil.", kind="unclear", need="öneri", ready=False), draft=card)
    assert _no_intent(turn) and _offered(turn) == ["Bir şey satmak", "Usta bulmak"]
    assert not _no_intent(Turn(out=TurnOut(reply="Ne yapalım?", kind="unclear", object="saat", ready=False), draft=None))


@db
async def test_agent_tells_what_it_knows_about_me(client):  # noqa: F811
    cl = await _guest(client)
    await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    r = (await cl.post("/v1/chat", json={"message": "Hakkımda"})).json()
    assert r["intent_id"] is None and "Kişisel" in r["reply"] and "boyatmak" in r["reply"] and "kisiyi_bekliyor" in r["reply"]
    assert any(b["type"] == "links" and len(b["items"]) == 2 for b in r["screen"]["blocks"])


@db
async def test_sensitive_job_and_role_names_never_reach_the_model(client, monkeypatch):  # noqa: F811
    from app.agent import intents, jobs
    from app.llm import transfer

    sent, real = [], intents.call_json

    async def spy(conn, **kw):
        sent.append(kw["user"])
        return await real(conn, **kw)

    cl = await _guest(client)
    a = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    b = (await cl.post("/v1/chat", json={"message": "Telefonumu satmak istiyorum"})).json()["intent_id"]
    with psycopg.connect(ADMIN) as c:
        me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (a,)).fetchone()[0]
        role = c.execute("""INSERT INTO core.nodes (owner_id, kind, name, attributes)
                            VALUES (%s, 'role', 'meclis_uyesi', '{"label": "Meclis üyeliği", "sensitive": true}') RETURNING id""", (me,)).fetchone()[0]
        edge = c.execute("""INSERT INTO core.edges (owner_id, source_id, target_id, role, status)
                            VALUES (%s, %s, %s, 'holds_role', 'active') RETURNING id""", (me, me, role)).fetchone()[0]
        c.execute("""UPDATE core.intents SET constraints = constraints || '{"sensitive_flag": true}' WHERE id = %s""", (a,))   # rizasi yok
        c.execute("UPDATE core.intents SET role_edge_id = %s WHERE id = %s", (edge, b))
    monkeypatch.setattr(intents, "call_json", spy)
    monkeypatch.setattr(answers, "call_json", spy)
    monkeypatch.setattr(jobs, "special_data_allowed", lambda: False)
    monkeypatch.setattr(transfer, "special_data_allowed", lambda: False)
    r = (await cl.post("/v1/chat", json={"message": "Hakkımda"})).json()
    assert len(sent) == 2 and all("Telefonumu" in s for s in sent)
    assert not any("boyatmak" in s or "Meclis" in s for s in sent) and '"adi_verilmeyen_kayit": 1' in sent[1]
    assert len(next(x for x in r["screen"]["blocks"] if x["type"] == "links")["items"]) == 2       # kisi kendi listesinde gorur
