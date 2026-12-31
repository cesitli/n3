"""Planlama akisi (032), benzer yarim is, bos taslaklar ve bolmede kopya is.

Ilk kisim veritabani istemez; ikinci kisim N3_TEST_ADMIN_URL ile uctan uca calisir.
"""
import json
from pathlib import Path

import httpx
import psycopg
import pytest

from app import actions
from app.agent import intents, jobs, journeys, prompts, split, stored
from app.agent.jobs import similar_titles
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
    assert [q["label"] for q in actions.questions("plan_event")] == ["Kimlerle?", "Tarih / saat?", "Mekân / seçenekler?"]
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
        assert labels == ["İsteğini anladım", "Detayları netleştir", "Sonucu ilan et"]
    finally:
        actions.set_current(None)


def test_plan_steps_have_no_quote_or_listing_step():
    steps = jobs.plan_steps("collect", 0, 0, "plan_event", answered={"who"})
    labels = [s["label"] for s in steps]
    assert labels == ["İsteğini anladım", "Detayları netleştir", "Katılımcılara sor / oylama bağlantısı hazırla",
                      "Sonucu kesinleştir"]
    assert [s["status"] for s in steps] == ["done", "now", "next", "next"]
    assert not any("teklif" in x.lower() or "ilan" in x.lower() or "aranıyor" in x.lower() for x in labels)
    conf = jobs.plan_steps("confirm", 0, 0, "plan_event")
    assert [s["status"] for s in conf] == ["done", "done", "now", "next"]
    sent = jobs.plan_steps("gathering", 0, 0, "plan_event", linked=True)
    assert [s["status"] for s in sent] == ["done", "done", "done", "now"]
    assert jobs.status_line("collect", 0, 0, route="plan_event") == "Planı birlikte kuruyoruz."


def test_undecided_job_has_no_commercial_plan():
    assert jobs.undecided("unknown") and jobs.undecided(None) and jobs.undecided("unclear")
    assert not jobs.undecided("get_service") and not jobs.undecided("plan_event")
    assert not jobs.undecided("offer_booking")
    row = {"id": "00000000-0000-0000-0000-000000000001", "kind": "unknown", "phase": "collect", "goal_summary": "Casio saat",
           "constraints": {"first_message": "Casio saat"}, "links": 0, "quotes": 0, "updated_at": __import__("datetime").datetime.now()}
    s = jobs._summary_row(row)
    assert s["undecided"] is True and s["progress"] == 0 and s["status"] == jobs.UNDECIDED_STATUS
    from app.screens import live

    ctx = {"is": {"baslik": "Casio saat", "durum": jobs.UNDECIDED_STATUS, "plan": [], "bilinenler": []},
           "sohbet": [], "kayitlar": {}, "kendi_kaydi": None}
    scr = live.finalize(live.undecided_screen(ctx), ctx, by="rules")
    texts = json.dumps(scr, ensure_ascii=False)
    assert "Niyetin netleştiğinde önizleme ve adımlar burada oluşacak" in texts
    assert "aranıyor" not in texts and "teklif" not in texts.lower() and "Görünür olursa" not in texts


def test_plan_poll_share_and_options():
    from app.agent import plan

    c = {"answers": [{"id": "who", "label": "Kimlerle?", "value": "İş arkadaşları", "raw": "a", "type": "single_select"},
                     {"id": "place", "label": "Mekân / seçenekler?", "value": "Restoran, Kafe", "raw": ["a", "b"],
                      "type": "multi_select"},
                     {"id": "when", "label": "Tarih / saat?", "value": "Geçildi", "raw": None}]}
    assert plan.lines_of(c) == ["Kimlerle: İş arkadaşları", "Mekân / seçenekler: Restoran, Kafe"]
    assert plan.options_of(c) == ["Restoran", "Kafe"]
    t = plan.share_text("Bu akşam iş yemeği", plan.lines_of(c), "https://x/oy/abc")
    assert t.startswith("Bu akşam iş yemeği\n") and t.endswith("https://x/oy/abc")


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
    assert d is not None and d.components[0].id == "when" and d.title == "Tarih / saat?"
    assert intents._steps_draft("plan_event", [{"id": q["id"]} for q in actions.questions("plan_event")]) is None
    assert intents._steps_draft("get_service", []) is None
    # gorulup bos birakilan soru yeniden sorulmaz
    assert intents._steps_draft("plan_event", [], ["who"]).components[0].id == "when"
    # yol kartinda da plan secilebilir (sozlukten)
    assert "plan_event" in [o.id for o in stored.route_draft("x").components[0].options]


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
    assert "NOT IN ('quote', 'listing', 'plan', 'record', 'steps', 'page_setup')" in m31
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
async def test_plan_flow_poll_and_finalize_without_quotes(client):  # noqa: F811
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND name = 'plan_made'").fetchone():
            pytest.skip("032_plan_flow.sql yuklu degil")
        if not c.execute("SELECT 1 FROM pg_proc WHERE proname = 'plan_poll_vote'").fetchone():
            pytest.skip("033_plan_poll.sql yuklu degil")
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
        assert [s["label"] for s in d["plan"]] == ["İsteğini anladım", "Detayları netleştir",
                                                     "Katılımcılara sor / oylama bağlantısı hazırla", "Sonucu kesinleştir"]
        for _ in range(3):   # Kimlerle? Tarih / saat? Mekan / secenekler? (coklu secim)
            comp = card["components"][0]
            val = ["a", "b"] if comp["type"] == "multi_select" else "a"
            card = (await _answer(cl, card, {comp["id"]: {"value": val}}))["card"]
        assert card["title"] == "Özet: doğru mu?"
        assert "teklif" not in json.dumps(card["components"], ensure_ascii=False).lower().replace("teklif istenmez", "")
        sent = await _answer(cl, card, {"ok": {"value": True}}, action="confirm")
        poll = sent["result"]["poll"]
        assert sent["card"] is None and poll["url"] and "/oy/" in poll["url"] and poll["options"] == ["Restoran", "Kafe"]
        assert poll["wa"].startswith("https://wa.me/?text=")
        d = (await cl.get(f"/v1/jobs/{iid}")).json()
        assert d["phase"] == "gathering" and [s["status"] for s in d["plan"]] == ["done", "done", "done", "now"]
        v = (await cl.get(f"/v1/jobs/{iid}/plan")).json()
        assert v["url"] == poll["url"] and v["tally"]["yes"] == 0   # ayni baglanti yeniden gosterilir
        token = poll["url"].rsplit("/oy/", 1)[1]
        # katilimci: oturumsuz (oturum cerezi bir kenara alinir)
        jar = httpx.Cookies(client.cookies)
        client.cookies.clear()
        pk = (await client.get(f"/v1/oy/{token}")).json()
        assert pk["title"] == "Bu akşam iş yemeği" and pk["options"] == ["Restoran", "Kafe"] and pk["open"] is True
        assert (await client.post(f"/v1/oy/{token}", json={"voter": "voter-aaaa1", "name": "Ali", "attend": True,
                                                           "option": "Kafe"})).status_code == 200
        assert (await client.post(f"/v1/oy/{token}", json={"voter": "voter-bbbb2", "attend": False})).status_code == 200
        bad = await client.post(f"/v1/oy/{token}", json={"voter": "voter-cccc3", "attend": True, "option": "Sinema"})
        assert bad.status_code == 422
        t = (await client.post(f"/v1/oy/{token}", json={"voter": "voter-aaaa1", "name": "Ali", "attend": True,
                                                        "option": "Restoran"})).json()["tally"]
        assert t == {"yes": 1, "no": 1, "options": {"Restoran": 1}}   # ayni kisinin son yaniti gecerli
        assert (await client.get("/v1/oy/" + "x" * 32)).status_code == 404
        client.cookies = jar
        # sahibi: kim ne dedi, sonra kesinlestir
        v = (await cl.get(f"/v1/jobs/{iid}/plan")).json()
        assert [p["name"] for p in v["tally"]["people"]] == ["İsimsiz", "Ali"]
        assert (await cl.post(f"/v1/jobs/{iid}/plan/finalize", json={"option": "Sinema"})).status_code == 422
        done = (await cl.post(f"/v1/jobs/{iid}/plan/finalize", json={"option": "Restoran"})).json()["result"]
        assert done["outcome"] == "plan_made" and "Seçilen: Restoran" in done["plan"]["lines"]
        with psycopg.connect(ADMIN, autocommit=True) as c:
            st, n = c.execute("""SELECT state, (SELECT count(*) FROM core.events e WHERE e.intent_id = i.id
                                                   AND e.kind IN ('quote_request_created', 'magic_link_created'))
                                   FROM core.intents i WHERE id = %s""", (iid,)).fetchone()
        assert st == "closed" and n == 0
        d = (await cl.get(f"/v1/jobs/{iid}")).json()
        assert d["closed"] is True and d["result"]["outcome"] == "plan_made"
        # kesinlesen plana yanit degismez
        client.cookies.clear()
        assert (await client.post(f"/v1/oy/{token}", json={"voter": "voter-dddd4", "attend": True,
                                                           "option": "Kafe"})).status_code == 409
    finally:
        actions.set_current(None)


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_greeting_and_chitchat_open_no_job(client):  # noqa: F811
    cl = await _guest(client)
    # onceki (ekranda artik gorunmeyen) selamlar kapi aralamayi tetiklemez: sayi ekrandaki sohbetten gelir
    for _ in range(3):
        r = (await cl.post("/v1/chat", json={"message": "Merhaba"})).json()
        assert r["intent_id"] is None and r["card"] is None and intents.CHAT_DOOR not in r["reply"]
    assert "Hoş geldin" in r["reply"] and len(r["suggestions"]) >= 2
    assert "Plan yapmak" in r["suggestions"]          # oneriler islem sozlugunden, sabit ornek yok
    r = (await cl.post("/v1/chat", json={"message": "Naber, arabam bozuldu", "talk": 1})).json()
    assert r["intent_id"] is None and r["card"] is None and intents.CHAT_DOOR not in r["reply"]
    r = (await cl.post("/v1/chat", json={"message": "Sadece sohbet ediyorum", "talk": 2})).json()
    assert r["intent_id"] is None and intents.CHAT_DOOR in r["reply"] and r["suggestions"] == intents.CHAT_DOOR_SUGGESTIONS
    assert (await cl.get("/v1/jobs")).json()["jobs"] == []
    # 2. kademe: niyet onceki sohbetle dogdu, is arka planda acilir; baslik "Evet..." degil
    r = (await cl.post("/v1/chat", json={"message": "Evet, bir iş açalım", "talk": 3})).json()
    assert r["intent_id"] and r["card"]
    jobs_ = (await cl.get("/v1/jobs")).json()["jobs"]
    assert len(jobs_) == 1 and not jobs_[0]["title"].startswith("Evet")
    # bekleyen is varken selam ona deginir ve isi oneri olarak sunar
    r = (await cl.post("/v1/chat", json={"message": "Selam"})).json()
    assert r["reply"].startswith("Selam!") and "işin seni bekliyor" in r["reply"]
    assert r["suggestions"][0] == jobs_[0]["title"]


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_greeting_refusal_and_resume_are_answered_by_the_model(client):  # noqa: F811
    cl = await _guest(client)
    job = (await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})).json()
    assert job["intent_id"]
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        def calls() -> int:
            return conn.execute("SELECT count(*) FROM core.llm_calls WHERE purpose = 'converse'").fetchone()[0]
        before = calls()
        # selam modele gider; model suren isi gorur (sabit karsilama yok)
        r = (await cl.post("/v1/chat", json={"message": "Merhaba"})).json()
        assert calls() == before + 1 and r["intent_id"] is None and "iş yemeği" in r["reply"]
    # vazgecme: is acilmaz, ayni isle ilgili soru ya da "zaten acik" kalibi gelmez (iki kez de)
    for n in (1, 2):
        r = (await cl.post("/v1/chat", json={"message": "etmeyelim", "talk": n})).json()
        assert r["intent_id"] is None and r["card"] is None and r["resume"] is None
        assert r["reply"] != intents.DUPLICATE_REPLY and intents.CHAT_DOOR not in r["reply"]
    assert len((await cl.get("/v1/jobs")).json()["jobs"]) == 1
    # suren ise donmek: model listeden secer, sayfa dogrudan o ise gider
    r = (await cl.post("/v1/chat", json={"message": "İş yemeğine devam edelim"})).json()
    assert r["resume"]["intent_id"] == job["intent_id"] and r["resume"]["go"] is True


def test_navigation_words_match_only_short_clear_requests():
    from app.agent import navigate
    for t, key in (("işlerim", "isler"), ("İşlerimi göster", "isler"), ("ilanlarıma bak", "ilanlar"),
                   ("Ürünlerim", "urunler"), ("ürünlerimi göster", "urunler"), ("kataloğum", "urunler"),
                   ("Hesabım", "hesap"), ("rollerim neler", "roller"), ("şifrem", "hesap"),
                   ("faturalarım", "kredi"), ("Faturalarımı göster", "kredi"), ("kredim", "kredi")):
        assert (navigate.match(t) or {}).get("key") == key, t
    for t in ("bal stoğum bitti", "ürünlerimi satmak istiyorum", "ürünler", "Bekleyen randevularım", "Arabamı satmak istiyorum", "merhaba"):
        assert navigate.match(t) is None, t
    assert {d["key"] for d in navigate.destinations()} >= {"isler", "ilanlar", "roller", "hesap"}


def test_own_jobs_are_asked_in_words_not_with_a_search_box():
    from app.agent import navigate
    for t, state, words in (("yayındaki işlerimi göster", "live", ()), ("Yayında olan ilanlarım", "live", ()),
                            ("beni bekleyen işler", "you", ()), ("Beni bekleyenler", "you", ()),
                            ("hangi işlerim beni bekliyor", "you", ()), ("teklif gelen işlerim", "ready", ()),
                            ("teklif bekleyen işlerim neler", "answers", ()), ("yayındaki boya işlerim", "live", ("boya",)),
                            ("devam eden işlerim", None, ()), ("boya işimi bul", None, ("boya",)),
                            ("balkon temizliği işimi göster", None, ("balkon", "temizligi"))):
        a = navigate.asked_jobs(t)
        assert a is not None and (a.state or {}).get("is") == state and a.words == words, (t, a)
    # is acan, herkesin ilanlarini arayan ya da baska bir sey isteyen cumleler
    for t in ("boya işim var", "Evimi boyatmak istiyorum", "satılık ev ilanları göster", "yayındaki ilanlar", "bana iş bul",
              "temizlik işi arıyorum", "yayındaki satılık ev ilanları", "işlerim", "merhaba", "Bekleyen randevularım",
              "işimi büyütmek istiyorum", "boya işleri göster"):
        assert navigate.asked_jobs(t) is None, t


def test_job_groups_follow_the_badge_on_screen():
    from app.agent.jobs import job_groups
    for j, want in (({"phase": "collect"}, {"you"}), ({"phase": "fulfil", "quotes": 2}, {"live"}),
                    ({"phase": "awaiting_quotes"}, {"run", "answers"}), ({"phase": "awaiting_quotes", "quotes": 1}, {"ready"}),
                    ({"phase": "awaiting_quotes", "listed": True}, {"live", "answers"}),
                    ({"phase": "awaiting_quotes", "listed": True, "quotes": 1}, {"live", "ready"}),
                    ({"phase": "booking_live"}, {"live"}), ({"phase": "booking_live", "page_renew": {"ended": True}}, {"you"}),
                    ({"phase": "gathering", "planning": True}, {"live", "answers"})):
        assert job_groups(j) == want, j


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_own_jobs_are_found_in_chat(client):  # noqa: F811
    cl = await _guest(client)
    boya = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    yemek = (await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})).json()["intent_id"]

    async def ask(t, **kw):
        r = (await cl.post("/v1/chat", json={"message": t, **kw})).json()
        links = [b for b in (r["screen"] or {}).get("blocks", []) if b["id"] == "nav_jobs"]
        return r, {i["href"].removeprefix("/is/") for b in links for i in b["items"]}
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        def calls() -> int:
            return conn.execute("SELECT count(*) FROM core.llm_calls").fetchone()[0]
        before = calls()
        assert (await ask("boya işimi bul"))[1] == {boya}
        assert (await ask("beni bekleyen işler"))[1] == {boya, yemek}
        r, ids = await ask("yayındaki işlerim")
        assert not ids and r["reply"] and r["intent_id"] is None      # yok: nedeni soylenir, is acilmaz
        # isin icinden de sorulur: o is ve karti yerinde kalir
        r, ids = await ask("boya işimi göster", intent_id=yemek)
        assert ids == {boya} and r["intent_id"] == yemek and r["reply"]
        assert (await ask("işlerim", intent_id=yemek))[1] == {boya, yemek}
        # yayinda sayilmasi icin kaydin kendisi yayinda olmali
        conn.execute("""WITH n AS (INSERT INTO core.nodes (owner_id, kind, name, status, visibility, attributes)
                                   SELECT owner_id, 'listing', 'Boya', 'active', 'public', '{"side": "demand"}' FROM core.intents WHERE id = %s RETURNING id)
                        UPDATE core.intents SET phase = 'awaiting_quotes', constraints = constraints || jsonb_build_object('listing_id', n.id) FROM n WHERE core.intents.id = %s""", (boya, boya))
        assert (await ask("yayındaki işlerimi göster"))[1] == {boya}
        assert (await ask("beni bekleyen işler"))[1] == {yemek}
        assert calls() == before
    assert len((await cl.get("/v1/jobs")).json()["jobs"]) == 2
    other = await _guest(client)      # baskasinin isi gorunmez
    assert not (await other.post("/v1/chat", json={"message": "beni bekleyen işler"})).json()["screen"]


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_chat_works_as_navigation(client):  # noqa: F811
    cl = await _guest(client)
    job = (await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})).json()
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        def calls() -> int:
            return conn.execute("SELECT count(*) FROM core.llm_calls WHERE purpose = 'converse'").fetchone()[0]
        before = calls()
        # kisa ve acik istek: model cagrilmaz, isler sohbete konur
        r = (await cl.post("/v1/chat", json={"message": "İşlerim"})).json()
        assert calls() == before and r["intent_id"] is None and r["card"] is None
        ids = {b["id"]: b for b in r["screen"]["blocks"]}
        assert ids["nav_head"]["text"] == "İşlerim"
        assert ids["nav_jobs"]["items"][0]["href"] == "/is/" + job["intent_id"]
        # ilan yok: bos durum metni sozlukten
        r = (await cl.post("/v1/chat", json={"message": "ilanlarım", "talk": 1})).json()
        assert [b["type"] for b in r["screen"]["blocks"]] == ["header", "text"]
        # hesap: Panelim'in Bilgilerim sekmesindeki bloklar sohbette
        r = (await cl.post("/v1/chat", json={"message": "Hesabım", "talk": 2})).json()
        assert r["screen"]["place"] == "chat" and any(b["type"] in ("profile", "account", "guest_save")
                                                      for b in r["screen"]["blocks"])
        # faturalar: is acilmaz, baska sayfaya da gidilmez; kredi, faturalar bolumu acik olarak sohbete gelir
        r = (await cl.post("/v1/chat", json={"message": "faturalarım", "talk": 3})).json()
        assert r["intent_id"] is None and r["card"] is None
        assert [b["data"] for b in r["screen"]["blocks"] if b["type"] == "credit"] == [{"open": "payments"}]
        assert calls() == before
    # belirsiz istek: model listeden secer
    r = (await cl.post("/v1/chat", json={"message": "Rollerimi görmek istiyorum"})).json()
    assert r["intent_id"] is None and r["reply"] and any(b["type"] == "roles" for b in r["screen"]["blocks"])
    assert len((await cl.get("/v1/jobs")).json()["jobs"]) == 1   # gezinme is acmaz


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_daily_model_limit_degrades_instead_of_blocking(client, monkeypatch):  # noqa: F811
    from app.config import get_settings
    monkeypatch.setenv("N3_GUEST_DAILY_LLM_CALLS", "1")
    get_settings.cache_clear()
    try:
        cl = await _guest(client)
        assert (await cl.post("/v1/chat", json={"message": "Merhaba"})).json()["notice"] is None
        # hak doldu: hata yok, sohbet modelsiz surer ve acikca bildirilir
        r = await cl.post("/v1/chat", json={"message": "Merhaba", "talk": 1})
        assert r.status_code == 200 and "hakkın doldu" in r.json()["notice"] and r.json()["reply"]
        r = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()
        assert r["intent_id"] and "hakkın doldu" in r["reply"] and "Tam anlayamadım" not in r["reply"]
        # acik istek modelsiz de dogru yola gider: yol yeniden sorulmaz; kayitli soru yoksa uydurulmaz, tek ayrinti
        # kutusu gelir. Bos birakilinca ayni kart yinelenmez, yere gecilir.
        assert [c["id"] for c in r["card"]["components"]] == ["detail"]
        assert (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()["route"] == "get_service"
        nxt = await cl.post("/v1/cards/answer", json={"card_id": r["card"]["card_id"], "action": "submit",
                                                      "answers": {}})
        assert nxt.status_code == 200 and nxt.json()["card"]["components"][0]["type"] == "location"
        # gercekten belirsizse kategori sorulur
        r = (await cl.post("/v1/chat", json={"message": "Casio saat"})).json()
        assert r["card"]["components"][0]["id"] == "category"
        assert (await cl.get("/v1/me")).json()["usage"]["limit"] == 1
        # sinirsiz hesap (.env): ayni kullanici devam eder, panelde sinir 0 (sinirsiz)
        with psycopg.connect(ADMIN, autocommit=True) as conn:
            owner = conn.execute("SELECT owner_id FROM core.llm_calls ORDER BY created_at DESC LIMIT 1").fetchone()[0]
        monkeypatch.setenv("N3_LLM_UNLIMITED_OWNERS", str(owner))
        get_settings.cache_clear()
        assert (await cl.post("/v1/chat", json={"message": "Naber", "talk": 2})).json()["notice"] is None
        assert (await cl.get("/v1/me")).json()["usage"]["limit"] == 0
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_without_model_the_reply_comes_from_own_records(client, monkeypatch):  # noqa: F811
    """Model yanit veremediginde baskasina verilmis bir yanit gelmez; selam kisinin kendi isinden kurulur."""
    from app.config import get_settings
    cl = await _guest(client)
    said = (await cl.post("/v1/chat", json={"message": "Canım sıkkın"})).json()["reply"]
    monkeypatch.setenv("N3_GUEST_DAILY_LLM_CALLS", "1")
    get_settings.cache_clear()
    try:
        cl = await _guest(client)
        await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})
        r = (await cl.post("/v1/chat", json={"message": "Selam"})).json()
        assert "hakkın doldu" in r["notice"] and "iş yemeği" in r["reply"] and r["intent_id"] is None
        r = (await cl.post("/v1/chat", json={"message": "canim sikkin ya", "talk": 1})).json()
        assert r["reply"] != said
        r = (await cl.post("/v1/chat", json={"message": "Casio saat"})).json()
        assert r["card"]["components"][0]["id"] == "category"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_model_sees_earlier_talk_and_results_of_the_same_role_only(client):  # noqa: F811
    """Yeni acilan ekranda selam: onceki gunun sohbeti ve sonuclanan is modele gider; hassas konu, baska rol, baska kisi
    ve silinen sohbet gitmez."""
    from app.llm import client as llm
    from app.llm.fake import FakeProvider

    gorulen = []

    class Dinle(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            if purpose == "converse":
                gorulen.append(json.loads(user.split("\n\nOnceki", 1)[0]))
            return await super().complete_json(system, user, purpose=purpose, **kw)

    baska = await _guest(client)
    await baska.post("/v1/chat", json={"message": "Merhaba ben komşunun kedisini seviyorum"})
    cl = await _guest(client)
    llm.set_provider(Dinle())
    try:
        await cl.post("/v1/chat", json={"message": "Selam, bu hafta taşınıyoruz çok yoruldum"})
        assert "gecmis" not in gorulen[-1]                     # ilk konusma
        iid = (await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})).json()["intent_id"]
        with psycopg.connect(ADMIN, autocommit=True) as c:
            ben = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
            ekle = """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, created_at)
                      VALUES (%s, %s, 'chat', %s, %s, %s, now() - interval '1 day' + %s * interval '1 second')"""
            for n, (kind, t, rol) in enumerate([("chat_message", "Kanser tedavisi görüyorum", None), ("chat_reply", "Geçmiş olsun, yanındayım", None),
                                                ("chat_message", "Bahçeye salıncak kuracağım", None), ("chat_reply", "Ne güzel fikir", None),
                                                ("chat_message", "Şube müdürüyle konuştum", "00000000-0000-0000-0000-000000000001")]):
                me = kind == "chat_message"
                c.execute(ekle, (ben, "user" if me else "agent", "inbound" if me else "outbound", kind,
                                 json.dumps({"text": t, **({"role": rol} if rol else {})}), n))
            c.execute("""UPDATE core.intents SET state = 'closed', phase = 'closed', result = '{"outcome": "plan_made", "label": "Plan yapıldı"}'
                          WHERE id = %s""", (iid,))
        await cl.post("/v1/chat", json={"message": "Merhaba"})
        g = gorulen[-1]["gecmis"]
        metin = " ".join(m["metin"] for m in g["sohbet"])
        assert "taşınıyoruz" in metin and "salıncak" in metin and "Ne güzel fikir" in metin
        assert {m["ne_zaman"] for m in g["sohbet"]} == {"bugün", "dün"}
        assert not any(x in metin for x in ("Kanser", "Geçmiş olsun", "Şube", "kedisini"))
        assert [(j["sonuc"], j["ne_zaman"]) for j in g["sonuclanan_isler"]] == [("Plan yapıldı", "bugün")]
        # Ekrandaki sohbet iki kez gitmez
        await cl.post("/v1/chat", json={"message": "Nasılsın bakalım", "talk": 1})
        ekran, once = gorulen[-1]["onceki_sohbet"], gorulen[-1]["gecmis"]["sohbet"]
        assert ekran[0]["metin"] == "Merhaba" and "Merhaba" not in [m["metin"] for m in once]
        # Silinen sohbet bir daha baglam olmaz
        assert (await cl.post("/v1/me/chats/erase")).status_code < 300
        await cl.post("/v1/chat", json={"message": "Selam"})
        assert not gorulen[-1].get("gecmis", {}).get("sohbet")
    finally:
        llm.set_provider(None)


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_giving_up_inside_a_fresh_job_closes_it(client):  # noqa: F811
    cl = await _guest(client)
    job = (await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})).json()
    r = (await cl.post("/v1/chat", json={"message": "vazgeçtim", "intent_id": job["intent_id"]})).json()
    assert r["closed"] is True and r["intent_id"] is None and r["reply"]
    assert (await cl.get("/v1/jobs")).json()["jobs"] == []


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_chitchat_door_is_offered_by_model_only_with_a_topic(client):  # noqa: F811
    # ekranda onceki sohbet yok (konu yok): ucuncu mesajda bile kalip kapi cumlesi eklenmez
    cl2 = await _guest(client)
    r = (await cl2.post("/v1/chat", json={"message": "Selam, nasılsın?", "talk": 2})).json()
    assert r["intent_id"] is None and intents.CHAT_DOOR not in r["reply"]
    assert r["suggestions"] != intents.CHAT_DOOR_SUGGESTIONS


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_feelings_get_a_conversation_not_a_job_and_crisis_gets_help(client):  # noqa: F811
    cl = await _guest(client)
    a = (await cl.post("/v1/chat", json={"message": "Canım sıkkın"})).json()
    b = (await cl.post("/v1/chat", json={"message": "Canım sıkkın, işler üst üste geldi", "talk": 1})).json()
    c = (await cl.post("/v1/chat", json={"message": "Canım sıkkın yine", "talk": 2})).json()
    assert a["intent_id"] is None and b["intent_id"] is None and c["intent_id"] is None
    assert a["reply"] != b["reply"]                         # model onceki yanitini gorur, tekrarlamaz
    assert intents.CHAT_DOOR not in c["reply"] and c["suggestions"] == []   # duygu anında is onerisi yok
    # kriz: modele gitmez, metni kaydedilmez, acil yardima yonlendirir
    r = (await cl.post("/v1/chat", json={"message": "Artık yaşamak istemiyorum"})).json()
    assert r["intent_id"] is None and "112" in r["reply"]
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM core.events WHERE payload ->> 'text' ILIKE '%yaşamak istemiyorum%'"
                            ).fetchone()[0] == 0
    assert (await cl.get("/v1/jobs")).json()["jobs"] == []


def test_greeting_is_built_from_records_not_fixed_text():
    from datetime import datetime

    from app.agent import chitchat

    morning = datetime(2026, 12, 19, 5, 30, tzinfo=chitchat.TZ).replace(hour=8)
    assert chitchat.hello("merhaba", morning) == "Günaydın" and chitchat.hello("iyi akşamlar", morning) == "İyi akşamlar"
    assert chitchat.greeting("merhaba", [], [], now=morning).startswith("Günaydın! Hoş geldin.")
    jobs = [{"title": "Kombi tamiri", "phase": "confirm", "has_card": True, "quotes": 0}]
    assert "“Kombi tamiri” işin seni bekliyor" in chitchat.greeting("selam", jobs, [], now=morning)
    assert "2 teklif" in chitchat.greeting("selam", [{**jobs[0], "quotes": 2}], [], now=morning)
    c = chitchat.chips(jobs, set(), ["plan_event"])
    assert c[0] == "Kombi tamiri" and c[1] == "Plan yapmak" and len(c) == 4
    own = chitchat.chips([], {"booking"}, [])
    assert "Bekleyen randevularım" in own


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_unclear_intent_waits_without_commercial_steps(client):  # noqa: F811
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Casio saat"})).json()
    iid, card = r["intent_id"], r["card"]
    comp = card["components"][0]
    assert comp["decides"] is True and comp["required"] is True and comp["allow_other"] is False
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["undecided"] is True and d["plan"] == [] and d["route"] == "unknown"
    scr = (await cl.post(f"/v1/jobs/{iid}/screen", json={})).json()
    texts = json.dumps(scr, ensure_ascii=False)
    assert "Niyetin netleştiğinde önizleme ve adımlar burada oluşacak" in texts and "aranıyor" not in texts
    # akisi belirleyen soruda Bilmiyorum / Gec kabul edilmez
    bad = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "submit",
                                                    "answers": {comp["id"]: {"state": "unknown", "value": None}}})
    assert bad.status_code == 422
    await _answer(cl, card, {comp["id"]: {"value": "sell"}})
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["undecided"] is False and d["route"] != "unknown" and d["plan"]


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_chosen_role_scopes_new_job_and_similar_check(client):  # noqa: F811
    cl = await _guest(client)
    first = (await cl.post("/v1/chat", json={"message": "Klimam soğutmuyor"})).json()["intent_id"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        owner = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (first,)).fetchone()[0]
        node = c.execute("""INSERT INTO core.nodes (owner_id, kind, name, attributes, source)
                            VALUES (%s,'role','ebeveyn','{"label":"Ebeveyn"}','user') RETURNING id""", (owner,)).fetchone()[0]
        c.execute("""INSERT INTO core.edges (owner_id, source_id, target_id, role, status)
                     VALUES (%s,%s,%s,'holds_role','active')""", (owner, owner, node))
    a = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum", "role": "ebeveyn"})).json()
    j = next(x for x in (await cl.get("/v1/jobs")).json()["jobs"] if x["intent_id"] == a["intent_id"])
    assert j["role_key"] == "ebeveyn" and j["role"] == "Ebeveyn"
    # ayni rolde benzer is: "Bu rolde devam eden ..."
    r = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak", "role": "ebeveyn"})).json()
    assert r["resume"]["intent_id"] == a["intent_id"] and r["reply"].startswith("Bu rolde devam eden")
    # baska rolde ayni cumle: o rolde benzer is yok, yeni is acilir
    r = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak", "role": "personal"})).json()
    assert r["intent_id"] and r["intent_id"] != a["intent_id"]
    # kullanicida olmayan rol yok sayilir (model/kisisel)
    assert (await cl.post("/v1/chat", json={"message": "Klimam soğutmuyor", "role": "yok_rol"})).status_code == 200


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


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_talk_in_a_page_job_stays_in_that_job(client):  # noqa: F811
    """Sayfa kurulumu surerken yazilan ve yaniti o isin sohbetinde durur; baska isin ya da baskasinin sohbetine karismaz."""
    cl = await _guest(client)
    iid = (await cl.post("/v1/roles/personal/page", json={})).json()["intent_id"]
    for t in ("Neden kapak görseli gerekir?", "merhaba", "işlerim"):
        r = (await cl.post("/v1/chat", json={"message": t, "intent_id": iid})).json()
        assert r["reply"] and r["intent_id"] in (None, iid)
    said = [(x["who"], x["text"]) for x in (await cl.get(f"/v1/jobs/{iid}/timeline")).json()["items"] if x["who"] != "trace"]
    assert [w for w, _ in said][-6:] == ["me", "ai"] * 3 and not any(t.startswith("[") for _, t in said)
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["phase"] == "setup" and not d.get("closed")
    other = await _guest(client)      # baskasinin isine yazilmaz (ayni istemci, yeni kisi)
    r = await other.post("/v1/chat", json={"message": "merhaba", "intent_id": iid})
    assert r.status_code == 200
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM core.events WHERE intent_id = %s AND kind = 'chat_message'", (iid,)).fetchone()[0] == 3
    # hassas is: o sohbetin sozleri modele baglam olarak gitmez
    from uuid import UUID

    from app.agent.intents import _talk_at
    from app.db.pool import owner_tx
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        owner = conn.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
        async with owner_tx(owner) as c:
            assert await _talk_at(c, owner, UUID(iid)) == (UUID(iid), True)
        conn.execute("UPDATE core.intents SET constraints = constraints || '{\"sensitive_flag\": true}' WHERE id = %s", (iid,))
        async with owner_tx(owner) as c:
            assert await _talk_at(c, owner, UUID(iid)) == (UUID(iid), False)
        conn.execute("UPDATE core.intents SET state = 'closed' WHERE id = %s", (iid,))
        async with owner_tx(owner) as c:
            assert await _talk_at(c, owner, UUID(iid)) == (None, False)


def test_credit_part_and_screen_context():
    """Kredi istegi dogru bolumu acar, tutar yalniz yazilandir; bakilan ekran sozlukten bulunur, adres modele gitmez."""
    from app.agent import navigate

    d = navigate.by_key("kredi")
    for text, want in (("100 lira kredi yükle", {"open": "topup", "amount_kurus": 10_000}), ("1.250 TL yükleyeceğim", {"open": "topup", "amount_kurus": 125_000}),
                       ("faturam nerede", {"open": "payments"}), ("krediyi neye harcadım", {"open": "moves"}),
                       ("son yüklememi iade et", {"open": "lots"}), ("kredim", {"open": None})):
        assert navigate.credit_part(d, text) == want, text
    assert navigate.here("/stok")["ad"] == "Stok ve depolar"
    assert navigate.here("/belgeler/01a26819-7af8-7f5e-b504-27b11c7ae506")["ad"] == "Belgelerim"
    assert navigate.here("/") is None and navigate.here(None) is None and navigate.here("/olmayan") is None
    scr = {"blocks": [{"type": "header", "text": "Stok"}, {"type": "action", "href": "/stok"}]}
    assert navigate.stay(scr, "/stok") is None and navigate.stay(scr, "/kredim") == scr
