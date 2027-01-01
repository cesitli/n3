"""Uctan uca Dilim 1 akisi, gercek PostgreSQL 18 + pgvector uzerinde.

Calistirmak icin (001_core.sql yuklenmis bos bir veritabani):
  N3_TEST_ADMIN_URL=postgresql://postgres@/n3_dev?host=/var/run/postgresql&port=5436 \
  N3_TEST_API_PASSWORD=test_sifre pytest tests/test_flow_db.py
Ortam degiskeni yoksa test atlanir. Test sonunda kendi verisini silmez (yalnizca
benzersiz misafir kullanicilar olusturur); ayri bir test veritabani kullanin.
"""
import os
import re

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ADMIN = os.environ.get("N3_TEST_ADMIN_URL")
PW = os.environ.get("N3_TEST_API_PASSWORD", "n3_test_pw")
pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture
async def client(monkeypatch):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""DO $$ BEGIN
                       IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='n3_api') THEN
                         CREATE ROLE n3_api LOGIN IN ROLE n3_app; END IF; END $$""")
        c.execute(psycopg.sql.SQL("ALTER ROLE n3_api PASSWORD {}").format(psycopg.sql.Literal(PW)))
    # n3_api her zaman TCP + sifre ile baglanir (unix soketinde peer dogrulama basarisiz olur).
    p = conninfo_to_dict(ADMIN)
    host = p.get("host") or "127.0.0.1"
    if host.startswith("/"):
        host = "127.0.0.1"
    api_url = make_conninfo(host=host, port=p.get("port") or "5432", dbname=p["dbname"],
                            user="n3_api", password=PW)

    monkeypatch.setenv("N3_DATABASE_URL", api_url)
    monkeypatch.setenv("N3_HMAC_KEY", "t" * 64)
    monkeypatch.setenv("N3_LLM_PROVIDER", "fake")
    monkeypatch.setenv("N3_PUBLIC_BASE_URL", "https://test")
    monkeypatch.setenv("N3_SITEMAP_SECONDS", "0")
    monkeypatch.setenv("N3_DEV_ALLOW_UNVERIFIED_L2", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    from app import ratelimit
    from app.db import pool
    from app.llm import client as llm
    from app.main import app
    ratelimit.reset()
    llm.set_provider(None)
    await pool.close_pool()   # onceki bir testin (baska adres ya da dongu) havuzu kullanilmasin
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as cl:
        yield cl
    await pool.close_pool()
    get_settings.cache_clear()


async def _guest(cl):
    cl.cookies.clear()      # baska bir kisi: gecerli oturum varken uc yeni misafir acmaz
    r = await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    assert r.status_code == 200, r.text
    return cl


async def test_requires_session(client):
    r = await client.post("/v1/chat", json={"message": "merhaba"})
    assert r.status_code == 401


async def test_guest_requires_privacy_ack(client):
    r = await client.post("/v1/session/guest", json={"privacy_notice_ack": False, "notice_version": "v1"})
    assert r.status_code == 422


async def test_full_dilim1_flow(client):
    cl = await _guest(client)

    # 1) sohbet -> niyet -> dinamik kart
    r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım. Numaram 0532 111 22 33"})
    assert r.status_code == 200, r.text
    body = r.json()
    intent_id, card = body["intent_id"], body["card"]
    assert card["audience"] == "requester" and card["schema_version"] == "1"

    # 2) kart cevabi -> onay karti
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "samsun-atakum", "district": "Atakum", "radius": 10}},
        "note": {"value": "Kombi su akıtıyor"}}})
    assert r.status_code == 200, r.text
    confirm = r.json()["card"]
    assert confirm["components"][0]["type"] == "confirm"
    shared = {f["id"]: f["shared"] for f in confirm["components"][0]["summary_fields"]}
    assert shared == {"urgency": True, "area": True, "note": False}  # serbest metin paylasilmaz

    # ayni kart iki kez cevaplanamaz
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "x", "district": "Atakum", "radius": 10}}}})
    assert r.status_code == 409

    # 3) onay -> kisi secimi karti
    r = await cl.post("/v1/cards/answer", json={"card_id": confirm["card_id"], "action": "confirm",
                                                 "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["components"][0]["type"] == "contact_pick"

    # 4) rehberden secilen esnaf -> magic link + wa.me (gonderim kullanicida)
    r = await cl.post(f"/v1/intents/{intent_id}/providers",
                      json={"contacts": [{"name": "Ahmet Usta", "phone": "0 (532) 444 55 66"}]})
    assert r.status_code == 200, r.text
    wa = r.json()["links"][0]["wa_link"]
    assert wa.startswith("https://wa.me/905324445566?text=")
    from urllib.parse import unquote
    link = unquote(wa).split("buradan iletebilirsiniz: ")[1]
    token = link.rsplit("/q/", 1)[1]

    # 5) esnaf linki acar: GET tuketmez (iki kez acilabilir)
    async with httpx.AsyncClient(transport=client._transport, base_url="https://test") as esnaf:
        for _ in range(2):
            r = await esnaf.get(f"/q/{token}")
            assert r.status_code == 200, r.text
        pcard = r.json()["card"]
        assert pcard["audience"] == "provider" and len(pcard["components"]) <= 3
        assert "Kombi su akıtıyor" not in str(pcard)   # paylasilmayan alan gitmez
        assert "0532" not in str(pcard)
        assert r.headers["cache-control"] == "no-store"

        # gecersiz cevap reddedilir, token tuketilmez
        r = await esnaf.post(f"/q/{token}", json={"card_id": pcard["card_id"],
                                                  "answers": {"price": {"value": -5}, "when": {"value": "today"}}})
        assert r.status_code == 422
        # teklif
        r = await esnaf.post(f"/q/{token}", json={"card_id": pcard["card_id"],
                                                  "answers": {"price": {"value": 1500}, "when": {"value": "today"}}})
        assert r.status_code == 200, r.text
        # tek kullanimlik
        r = await esnaf.post(f"/q/{token}", json={"card_id": pcard["card_id"],
                                                  "answers": {"price": {"value": 1}, "when": {"value": "today"}}})
        assert r.status_code == 404
        # teklif tek kullanimlik; ayni baglanti artik is sohbetini acar (038), teklif karti gelmez
        v = (await esnaf.get(f"/q/{token}")).json()
        assert "card" not in v and v["room"]["can_quote"] is False

    # 6) karsilastirma karti: dogrulanmamis etiketli
    r = await cl.get(f"/v1/intents/{intent_id}/quotes")
    assert r.status_code == 200, r.text
    comp = next(c for c in r.json()["card"]["components"] if c["type"] == "comparison")
    q = comp["quotes"][0]
    assert q["price"] == 1500 and q["provider"] == "Ahmet Usta" and q["verified"] is False

    # 6b) vekil gorunumu: is listesi ve is karti (plan cekirdekten)
    r = await cl.get("/v1/jobs")
    assert r.status_code == 200, r.text
    row = next(j for j in r.json()["jobs"] if j["intent_id"] == intent_id)
    assert row["links"] == 1 and row["quotes"] == 1 and row["status"] == "1 teklif geldi."
    r = await cl.get(f"/v1/jobs/{intent_id}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["phase"] == "awaiting_quotes" and d["card"] is None
    assert [s["status"] for s in d["plan"]] == ["done", "done", "done", "done", "now"]
    assert any(k["source"] == "answer" and k["shared"] for k in d["known"])
    assert "0532" not in r.text

    # 6b2) panel: yalniz kendi verisi
    r = await cl.get("/v1/me")
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["level"] == "Misafir" and any(x["active"] for x in me["roles"])
    active = next(x for x in me["roles"] if x["active"])
    assert sum(a["count"] for a in active["actions"]) >= 1
    assert me["jobs"]["open"] >= 1 and me["jobs"]["quotes"] >= 1 and me["usage"]["used"] >= 1
    assert (await cl.delete("/v1/me/memories/00000000-0000-7000-8000-000000000000")).status_code == 404

    # 6c) ayni istek yeni is acmaz; selamlasma is acmaz; is kapatilinca baglanti olur
    r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım. Numaram 0532 111 22 33"})
    assert r.json()["intent_id"] == intent_id
    r = await cl.post("/v1/chat", json={"message": "Merhaba"})
    assert r.json()["intent_id"] is None and r.json()["reply"]
    r = await cl.post(f"/v1/jobs/{intent_id}/close", json={})
    assert r.status_code == 200, r.text
    assert (await cl.get(f"/v1/jobs/{intent_id}")).json()["result"]["label"] == "Vazgeçtim"   # salt okunur
    assert all(j["intent_id"] != intent_id for j in (await cl.get("/v1/jobs")).json()["jobs"])
    assert (await cl.post(f"/v1/jobs/{intent_id}/close", json={})).status_code == 404

    # 7) veritabani izleri: ham telefon saklanmadi, model cagrisi kaydedildi
    with psycopg.connect(ADMIN) as c:
        dump = c.execute("SELECT string_agg(payload::text, ' ') FROM core.events WHERE intent_id = %s",
                         (intent_id,)).fetchone()[0]
        assert "0532 111" not in dump and "[telefon]" in dump
        nodes = c.execute("SELECT attributes::text FROM core.nodes WHERE kind='provider_contact' AND name='Ahmet Usta'").fetchall()
        assert nodes and all("5324445566" not in n[0] for n in nodes)
        n = c.execute("SELECT count(*) FROM core.llm_calls WHERE intent_id = %s OR (intent_id IS NULL AND purpose='converse')",
                      (intent_id,)).fetchone()[0]
        assert n >= 2


async def test_owner_isolation(client):
    a = await _guest(client)
    r = await a.post("/v1/chat", json={"message": "boya badana ustası"})
    intent_id = r.json()["intent_id"]
    # ikinci misafir ayni niyeti goremez
    async with httpx.AsyncClient(transport=client._transport, base_url="https://test") as b:
        await _guest(b)
        assert (await b.get(f"/v1/intents/{intent_id}/quotes")).status_code == 404
        assert (await b.get(f"/v1/jobs/{intent_id}")).status_code == 404
        assert all(j["intent_id"] != intent_id for j in (await b.get("/v1/jobs")).json()["jobs"])
        r = await b.post(f"/v1/intents/{intent_id}/providers",
                         json={"contacts": [{"name": "X", "phone": "05321112233"}]})
        assert r.status_code == 404


async def test_l2_requires_verified_phone(client, monkeypatch):
    monkeypatch.setenv("N3_DEV_ALLOW_UNVERIFIED_L2", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "tesisat ustası"})
    body = r.json()
    card = body["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "a", "district": "Atakum", "radius": 5}}}})
    c2 = r.json()["card"]
    await cl.post("/v1/cards/answer", json={"card_id": c2["card_id"], "action": "confirm", "answers": {"ok": {"value": True}}})
    r = await cl.post(f"/v1/intents/{body['intent_id']}/providers",
                      json={"contacts": [{"name": "Y", "phone": "05321112233"}]})
    assert r.status_code == 403
    assert "telefon doğrulaması" in r.json()["detail"]
    assert r.headers.get("X-N3-Need") == "phone"  # arayuz dogrulama penceresini acar


async def test_greeting_gets_reply_without_intent(client):
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "merhaba"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["intent_id"] is None and b["card"] is None
    assert b["reply"] and b["suggestions"]


async def test_conversation_turns(client):
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Arabamı satmak istiyorum"})
    b = r.json()
    assert b["reply"] and b["card"]["provenance"]["source"] == "model"
    intent_id, card1 = b["intent_id"], b["card"]

    # kart yerine yazarak ek bilgi: ayni talep devam eder, yeni kart gelir, eski kart gecersizlesir
    r = await cl.post("/v1/chat", json={"message": "2018 model dizel", "intent_id": intent_id})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["intent_id"] == intent_id and b["card"]["card_id"] != card1["card_id"]
    card2 = b["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card1["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "Samsun", "district": "Atakum", "radius": 10}}}})
    assert r.status_code == 409

    # cevap -> ozet; satis yolu cekirdekten gelen metinle
    r = await cl.post("/v1/cards/answer", json={"card_id": card2["card_id"], "answers": {
        "urgency": {"state": "unknown"}, "area": {"value": {"area_id": "Samsun", "district": "Atakum", "radius": 10}}}})
    assert r.status_code == 200, r.text
    # kalan ayrintilar (turun alanlari ve fiyat, 072) bir kez sorulur, sonra ozet
    det = r.json()["card"]
    assert det["components"][-1]["id"] == "fiyat"
    r = await cl.post("/v1/cards/answer", json={"card_id": det["card_id"], "answers": {"fiyat": {"value": 900000}}})
    assert r.status_code == 200, r.text
    b = r.json()
    ok = next(c for c in b["card"]["components"] if c["type"] == "confirm")
    assert "ilan" in ok["label"] and b["reply"]   # satista ana yol ilan (021)

    # Duzelt -> yeniden soru karti (onay degil)
    r = await cl.post("/v1/cards/answer", json={"card_id": b["card"]["card_id"], "action": "back", "answers": {}})
    assert r.status_code == 200, r.text
    again = r.json()["card"]
    assert not any(c["type"] == "confirm" for c in again["components"])

    # tekrar cevap -> ozet -> onay -> kisi secimi basligi satis yoluna gore
    r = await cl.post("/v1/cards/answer", json={"card_id": again["card_id"], "answers": {
        "urgency": {"value": "this_week"}, "area": {"value": {"area_id": "Samsun", "district": "Atakum", "radius": 25}}}})
    det = r.json()["card"]
    assert det["prefill"]["fiyat"] == 900000   # Duzelt: onceki ayrintilar on-dolu gelir
    r = await cl.post("/v1/cards/answer", json={"card_id": det["card_id"], "answers": {"fiyat": {"value": 850000}}})
    conf = r.json()["card"]
    summary = next(c for c in conf["components"] if c["type"] == "confirm")["summary_fields"]
    assert {f["id"]: f["value"] for f in summary}["urgency"] == "Bu hafta"
    assert next(f["value"] for f in summary if f["label"] == "Fiyat") == "850.000 TL"
    r = await cl.post("/v1/cards/answer", json={"card_id": conf["card_id"], "action": "confirm",
                                                 "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["title"] == "Tanıdıklarına da sormak ister misin?"
    r = await cl.post(f"/v1/intents/{intent_id}/providers",
                      json={"contacts": [{"name": "Galeri", "phone": "05324445567"}]})
    from urllib.parse import unquote
    assert "satmak istediğim" in unquote(r.json()["links"][0]["wa_link"])


async def test_model_failure_falls_back_visibly(client, caplog):
    from app.llm import client as llm
    from app.llm.base import LLMError

    class Broken:
        name, tier = "broken", 3

        async def complete_json(self, system, user, *, purpose):
            raise LLMError("broken: HTTP 401")

    llm.set_provider(Broken())
    cl = await _guest(client)
    with caplog.at_level("WARNING", logger="n3"):
        r = await cl.post("/v1/chat", json={"message": "arabamı satacağım"})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["provenance"]["source"] == "fallback"
    text = caplog.text
    assert "HTTP 401" in text and "yedek" in text
    llm.set_provider(None)


async def test_multi_intent_message(client):
    from tests.test_split import SCENARIO
    cl = await _guest(client)
    with psycopg.connect(ADMIN) as c:
        t0 = c.execute("SELECT clock_timestamp()").fetchone()[0]
    r = await cl.post("/v1/chat", json={"message": SCENARIO})
    assert r.status_code == 200, r.text
    m = r.json()["multi"]
    assert r.json()["intent_id"] is None and len(m["items"]) >= 5
    cats = {p["category"] for p in m["pending"]}
    assert {"health", "council", "association"} <= cats
    roles = {x["key"]: x["status"] for x in m["roles"]}
    # fake saglayici split'e cevap vermez: kural yolu rol ADI onerir, roller dinamik dugumlerdir
    assert roles.get("isletme") == "proposed" and roles.get("es") == "proposed"
    assert roles.get("meclis_uyeligi") == "needs_consent"
    assert next(p for p in m["pending"] if p["category"] == "health")["role"] == "Ebeveyn"
    # hassas metin kaydedilmedi
    with psycopg.connect(ADMIN) as c:
        dump = c.execute("SELECT coalesce(string_agg(payload::text, ' '), '') FROM core.events "
                         "WHERE created_at > %s", (t0,)).fetchone()[0]
        assert "dişleri" not in dump and "meclis" not in dump
        idump = c.execute("SELECT coalesce(string_agg(constraints::text, ' '), '') FROM core.intents "
                          "WHERE created_at > %s", (t0,)).fetchone()[0]
        assert "dişleri" not in idump

    # isletme rolunu kabul et; meclis icin riza ver
    assert (await cl.post("/v1/roles/isletme", json={"accept": True})).status_code == 200
    r = await cl.post("/v1/consents", json={"category": "council", "role": "Meclis üyeliği", "consent": True,
                                            "text": "meclis üyesi olarak bazı belgeleri incelemem"})
    assert r.status_code == 200, r.text
    me = (await cl.get("/v1/me")).json()
    keys = {x["key"]: x["proposed"] for x in me["roles"]}
    assert keys.get("isletme") is False and keys.get("meclis_uyeligi") is False

    # coklu mesajdan dogan is: ilk soru karti istege bagli uretilir
    iid = m["items"][0]["intent_id"]
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["card"] is None and d["phase"] == "collect"
    r = await cl.post(f"/v1/jobs/{iid}/next", json={})
    assert r.status_code == 200 and r.json()["card"], r.text
    assert (await cl.post(f"/v1/jobs/{iid}/next", json={})).status_code == 409


async def test_one_request_in_many_sentences_is_one_job(client):
    """Virgul ve nokta is sayisi degildir: tek istek tek is acar, sorulari o isin kartinda gelir."""
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Atakum'da ev var, 2 oda boyatacağım. Usta arıyorum, cumartesi gelsin."})).json()
    assert r["intent_id"] and r["multi"] is None and r["reply"]
    assert len((await cl.get("/v1/jobs")).json()["jobs"]) == 1


async def test_three_requests_stay_three_jobs_without_model(client):
    """Model yanit vermezse de uc ayri istek uc is olur; tek istegin ayrintilari is olmaz."""
    from app.llm import client as llm
    from app.llm.base import LLMError, LLMProvider

    class Broken(LLMProvider):
        name, tier = "broken", 3

        async def complete_json(self, system, user, *, purpose):
            raise LLMError("broken: HTTP 500")

    llm.set_provider(Broken())
    try:
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum, eski arabamı da satacağım. "
                                             "Kızıma matematik hocası arıyorum."})).json()
        assert len(r["multi"]["items"]) == 3
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "Atakum'da ev var, 2 oda boyatacağım. Usta arıyorum, cumartesi gelsin."})).json()
        assert r["intent_id"] and r["multi"] is None
    finally:
        llm.set_provider(None)


async def test_single_sensitive_message_needs_consent(client):
    """8.1/8.2 (v1.2): tek cumlelik hassas mesaj rizasiz kaydedilmez; rizayla is acilir ve ilerler."""
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "kızımın dişleri ağrıyor, iyi bir diş kliniği lazım"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["intent_id"] is None and body["multi"]["pending"][0]["category"] == "health"
    p = body["multi"]["pending"][0]
    r = await cl.post("/v1/consents", json={"category": "health", "role": p["role"], "text": p["text"],
                                            "consent": True})
    assert r.status_code == 200, r.text
    iid = r.json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{iid}/next", json={})
    assert r.status_code == 200 and r.json()["card"], r.text


async def _to_pick(cl, message):
    r = await cl.post("/v1/chat", json={"message": message})
    b = r.json()
    iid, card = b["intent_id"], b["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "this_week"}, "area": {"value": {"area_id": "Samsun", "district": "Atakum", "radius": 25}}}})
    conf = await _past_details(cl, r.json()["card"])
    r = await cl.post("/v1/cards/answer", json={"card_id": conf["card_id"], "action": "confirm",
                                                 "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    return iid


async def _past_details(cl, card, answers=None):
    """Satan tarafta ozetten once kalan ayrintilar karti (listing_card.details_draft): bos birakilabilir."""
    if any(c["type"] == "confirm" for c in card["components"]):
        return card
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": answers or {}})
    assert r.status_code == 200, r.text
    return r.json()["card"]


async def test_visibility_suggestions_and_interest(client):
    """13.11: sartlar onaylaninca gorunur; baska kullanici onerilerde gorur, numarasini yalniz sahibine birakir."""
    from app.main import app
    seller = await _guest(client)
    sid = await _to_pick(seller, "Arabamı satmak istiyorum")
    m = (await seller.get(f"/v1/jobs/{sid}/match")).json()
    v = m["visibility"]
    assert not v["on"] and v["terms_needed"] and v["blocked"] is None and v["preview"]["side"] == "supply"
    assert (await seller.post(f"/v1/jobs/{sid}/visibility", json={"on": True})).status_code == 412
    r = await seller.post(f"/v1/jobs/{sid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200 and r.json()["on"], r.text

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as buyer:
        await _guest(buyer)
        bid = (await buyer.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
        m = (await buyer.get(f"/v1/jobs/{bid}/match")).json()
        assert m["visibility"]["blocked"]  # ozet onaylanmadan gorunur yapilamaz
        s = next(x for x in m["suggestions"] if x["title"] == "Arabamı satmak istiyorum")
        assert s["side"] == "supply" and s["match"] and not s["interested"]
        assert "owner" not in str(m) and "+90" not in str(m)
        lid = s["listing_id"]
        tid = (await buyer.post("/v1/chat", json={"message": "telefon almak istiyorum"})).json()["intent_id"]
        other = (await buyer.get(f"/v1/jobs/{tid}/match")).json()["suggestions"]
        assert all(x["listing_id"] != lid for x in other)  # alakasiz konu onerilmez
        r = await buyer.post(f"/v1/listings/{lid}/interest", json={"phone": "0532 111 22 33", "note": "Nakit alırım",
                                                                  "intent_id": bid, "consent": True})
        assert r.status_code == 200 and r.json()["duplicate"] is False, r.text
        r = await buyer.post(f"/v1/listings/{lid}/interest", json={"phone": "05321112233", "consent": True})
        assert r.json()["duplicate"] is True
        m = (await buyer.get(f"/v1/jobs/{bid}/match")).json()
        assert next(x for x in m["suggestions"] if x["listing_id"] == lid)["interested"]

        got = (await seller.get(f"/v1/jobs/{sid}/match")).json()["interests"]
        assert "phone" not in got[0] and got[0]["note"] == "Nakit alırım"                  # numara gosterilmez, konusma vardir (147)
        oda = f"/v1/talks/interest/{r.json()['talk']}"
        assert got[0]["id"] == r.json()["talk"] and got[0]["unread"] == 0
        r = await seller.post(oda + "/messages", json={"text": "Hâlâ duruyor, yarın bakabilirsin."})
        assert r.status_code == 200 and "Nakit alırım" in r.json()["room"]["items"][0]["text"], r.text
        assert (await seller.post(oda + "/messages", json={"text": "0532 111 22 33'ten ara"})).status_code == 422
        r = (await buyer.get(oda)).json()["room"]
        assert r["side"] == "requester" and any("yarın" in i["text"] for i in r["items"]) and "+90" not in str(r)
        assert got[0]["from"]["title"] == "Araba almak istiyorum"
        assert (await seller.get("/v1/me")).json()["interests"][0]["listing_title"] == "Arabamı satmak istiyorum"
        # kendi kaydina ilgi bildirilemez
        assert (await seller.post(f"/v1/listings/{lid}/interest",
                                  json={"phone": "05321112233", "consent": True})).status_code == 404

        # kapatinca kaybolur
        assert (await seller.post(f"/v1/jobs/{sid}/visibility", json={"on": False})).json() == {"on": False}
        m = (await buyer.get(f"/v1/jobs/{bid}/match")).json()
        assert all(x["listing_id"] != lid for x in m["suggestions"])
        r = await buyer.post(f"/v1/listings/{lid}/interest", json={"phone": "05329998877", "consent": True})
        assert r.status_code == 404

    # sartlar rol icin bir kez: ikinci kez onaysiz acilir; is kapaninca gorunurluk kalkar
    r = await seller.post(f"/v1/jobs/{sid}/visibility", json={"on": True})
    assert r.status_code == 200, r.text
    assert (await seller.post(f"/v1/jobs/{sid}/close", json={})).status_code == 200
    with psycopg.connect(ADMIN) as c:
        st = c.execute("SELECT status FROM core.nodes WHERE id = %s", (lid,)).fetchone()[0]
    assert st == "archived"


async def test_sensitive_job_cannot_be_visible(client):
    cl = await _guest(client)
    r = await cl.post("/v1/consents", json={"category": "health", "role": "Ebeveyn", "consent": True,
                                            "text": "kızımın dişleri için klinik"})
    iid = r.json()["intent_id"]
    m = (await cl.get(f"/v1/jobs/{iid}/match")).json()
    assert "özel nitelikli" in m["visibility"]["blocked"]
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 409


async def test_expired_card_is_renewed(client):
    """Suresi dolan bekleyen kart: is karti onu vermez, cevap 410 doner, /next yenisini kurar."""
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    assert r.status_code == 200, r.text
    intent_id, card = r.json()["intent_id"], r.json()["card"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        # events yalniz eklenebilir: ayni kartin suresi dolmus kopyasi en son kayit olur
        c.execute("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                     SELECT owner_id, intent_id, actor_kind, channel, direction, kind,
                            jsonb_set(payload, '{expires_at}', '"2020-01-01T00:00:00Z"')
                       FROM core.events WHERE kind = 'card_rendered' AND payload ->> 'card_id' = %s""",
                  (card["card_id"],))

    d = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert d["card"] is None and d["card_stale"] is True

    comp = next(x for x in card["components"] if x["required"])
    ans = {comp["id"]: {"state": "skipped"}} if comp["type"] != "single_select" else \
        {comp["id"]: {"state": "answered", "value": comp["options"][0]["id"]}}
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": ans, "action": "submit"})
    assert r.status_code == 410, r.text

    r = await cl.post(f"/v1/jobs/{intent_id}/next", json={})
    assert r.status_code == 200, r.text
    fresh = r.json()["card"]
    assert fresh["card_id"] != card["card_id"]
    d = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert d["card"]["card_id"] == fresh["card_id"] and d["card_stale"] is False

    # yeni kart taze: ikinci /next reddedilir
    r = await cl.post(f"/v1/jobs/{intent_id}/next", json={})
    assert r.status_code == 409


async def test_fallback_card_is_replaced_when_model_returns(client):
    """Model yokken gosterilen yedek kart ("Ne yapmak istiyorsunuz?"), model donunce konuya uygun kartla degisir."""
    from app.llm import client as llm
    from app.llm.base import LLMError
    from app.llm.fake import FakeProvider

    class Broken:
        name, tier = "broken", 3

        async def complete_json(self, system, user, *, purpose):
            raise LLMError("broken: HTTP 503")

    class Back(FakeProvider):
        name = "back"

    llm.set_provider(Broken())
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    intent_id, old = r.json()["intent_id"], r.json()["card"]
    assert old["provenance"]["source"] == "fallback"

    # model yokken bile acik istegin yolu ucuz katmanda bulunur: kategori sorulmaz
    assert [c["id"] for c in old["components"]] == ["detail"]

    llm.set_provider(Back())
    d = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert d["card"] is None and d["card_stale"] is True
    r = await cl.post(f"/v1/jobs/{intent_id}/next", json={})
    assert r.status_code == 200, r.text
    new = r.json()["card"]
    assert new["provenance"]["source"] != "fallback" and new["card_id"] != old["card_id"]
    llm.set_provider(None)


async def test_repeated_message_renews_stale_card(client):
    """Ayni istek tekrar yazilinca bayat (yedek) kart sunucuda yenilenir; sayfa eski surumde olsa da kart gelir."""
    from app.llm import client as llm
    from app.llm.base import LLMError
    from app.llm.fake import FakeProvider

    class Broken:
        name, tier = "broken", 3

        async def complete_json(self, system, user, *, purpose):
            raise LLMError("broken: HTTP 503")

    class Back(FakeProvider):
        name = "back"

    llm.set_provider(Broken())
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Mutfağı boyatmak istiyorum"})
    intent_id = r.json()["intent_id"]
    assert r.json()["card"]["provenance"]["source"] == "fallback"

    llm.set_provider(Back())
    r = await cl.post("/v1/chat", json={"message": "Mutfağı boyatmak istiyorum"})
    body = r.json()
    assert body["intent_id"] == intent_id and body["card"]["provenance"]["source"] != "fallback"
    d = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert d["card"]["card_id"] == body["card"]["card_id"]

    # kart tazeyken tekrar yazmak karti degistirmez; sayfa bekleyen karti is kartindan gosterir
    r = await cl.post("/v1/chat", json={"message": "Mutfağı boyatmak istiyorum"})
    assert r.json()["card"] is None
    llm.set_provider(None)


async def test_fallback_after_round_limit_still_asks_model(client):
    """Model uzun sure yokken tur sayaci sinira dayansa da, cevap yoksa model donunce konuya uygun kart gelir."""
    from app.llm import client as llm
    from app.llm.base import LLMError
    from app.llm.fake import FakeProvider

    class Broken:
        name, tier = "broken", 3

        async def complete_json(self, system, user, *, purpose):
            raise LLMError("broken: HTTP 503")

    class Back(FakeProvider):
        name = "back"

    llm.set_provider(Broken())
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Salonu boyatmak istiyorum"})
    intent_id = r.json()["intent_id"]
    for _ in range(5):  # her yenileme yine yedek kart verir, tur sayaci artar
        r = await cl.post(f"/v1/jobs/{intent_id}/next", json={})
        assert r.status_code == 200, r.text
    with psycopg.connect(ADMIN) as c:
        rnd = c.execute("SELECT (constraints ->> 'round')::int FROM core.intents WHERE id = %s",
                        (intent_id,)).fetchone()[0]
    assert rnd >= 4

    llm.set_provider(Back())
    r = await cl.post(f"/v1/jobs/{intent_id}/next", json={})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["provenance"]["source"] != "fallback"
    llm.set_provider(None)


async def test_local_service_requires_district(client):
    """Yerel hizmette il + ilce zorunlu: konum Bilmiyorum/Gec ile ya da ilcesiz gecilemez."""
    cl = await _guest(client)
    card = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["card"]
    area = next(c for c in card["components"] if c["type"] == "location")
    assert area["require_district"] and area["required"]
    for bad in ({"state": "skipped"}, {"value": {"area_id": "Samsun", "radius": 10}}):
        r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
            "urgency": {"value": "today"}, "area": bad}})
        assert r.status_code == 422, r.text
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "Samsun", "district": "Terme", "radius": 10}}}})
    conf = r.json()["card"]
    assert conf["components"][-1]["type"] == "confirm"
    assert any(f["value"] == "Samsun / Terme (10 km)" for f in conf["components"][-1]["summary_fields"])


def test_location_gate_rules():
    from app.agent.intents import _local_place, needs_place
    from app.cards.validate import parse_model_draft
    from app.llm.fake import _card
    assert needs_place("get_service", []) and needs_place("booking", [{"raw": {"area_id": "Samsun", "radius": 5}}])
    assert not needs_place("get_service", [{"raw": {"area_id": "Samsun", "district": "Terme", "radius": 5}}])
    assert not needs_place("sell_asset", [])
    d = _local_place(parse_model_draft(_card()), "get_service", {"area_id": "Samsun", "district": "Terme"})
    loc = next(c for c in d.components if c.type == "location")
    assert loc.require_district and d.prefill["area"] == {"area_id": "Samsun", "district": "Terme"}
    assert not next(c for c in _local_place(parse_model_draft(_card()), "rent", None).components
                    if c.type == "location").require_district


async def test_repeated_answers_become_confirmable_memory(client):
    """Ayni konum iki iste verilince hafiza onerisi olur; onaylaninca sonraki kartta on-dolu gelir."""
    cl = await _guest(client)
    for msg in ("Evimi boyatmak istiyorum", "Klimam soğutmuyor usta lazım"):
        card = (await cl.post("/v1/chat", json={"message": msg})).json()["card"]
        r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
            "urgency": {"value": "today"},
            "area": {"value": {"area_id": "Samsun", "district": "Terme", "radius": 10}}}})
        assert r.status_code == 200, r.text
    mems = (await cl.get("/v1/me")).json()["memories"]
    m = next(x for x in mems if x["content"] == "Konum: Samsun / Terme")
    assert m["proposed"]
    assert not any("Bugün" in x["content"] for x in mems)  # gecici cevaplar hatirlanmaz
    card = (await cl.post("/v1/chat", json={"message": "Mutfak musluğum damlatıyor tamir"})).json()["card"]
    assert "area" not in card["prefill"]  # onaylanmadan kullanilmaz
    assert (await cl.post(f"/v1/me/memories/{m['id']}", json={"accept": True})).status_code == 200
    mems = (await cl.get("/v1/me")).json()["memories"]
    assert not next(x for x in mems if x["id"] == m["id"])["proposed"]
    card = (await cl.post("/v1/chat", json={"message": "Kombim arızalı usta lazım"})).json()["card"]
    assert card["prefill"]["area"] == {"area_id": "Samsun", "district": "Terme"}


async def test_stale_drafts_go_to_archive(client):
    cl = await _guest(client)
    iid = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    assert [j["intent_id"] for j in (await cl.get("/v1/jobs")).json()["jobs"]] == [iid]
    with psycopg.connect(ADMIN) as c:  # 49 saat once dokunulmus gibi (touch tetikleyicisi atlanir)
        c.execute("SET session_replication_role = replica")
        c.execute("UPDATE core.intents SET updated_at = now() - interval '49 hours' WHERE id = %s", (iid,))
    assert (await cl.get("/v1/jobs")).json()["jobs"] == []
    arch = (await cl.get("/v1/jobs?archived=true")).json()["jobs"]
    assert [j["intent_id"] for j in arch] == [iid] and arch[0]["archived"]
    p = (await cl.get("/v1/me")).json()
    assert p["jobs"]["archived"] == 1 and p["jobs"]["need_you"] == 0
    assert p["guest_save"]["days"] == 30
    assert (await cl.post(f"/v1/jobs/{iid}/restore", json={})).status_code == 200
    assert [j["intent_id"] for j in (await cl.get("/v1/jobs")).json()["jobs"]] == [iid]


async def test_panel_kind_labels_are_fixed(client):
    from app.agent.journeys import kind_labels
    cl = await _guest(client)
    iid = (await cl.post("/v1/chat", json={"message": "Arabamı satmak istiyorum"})).json()["intent_id"]
    with psycopg.connect(ADMIN) as c:  # model serbest eylem yazmis olsa da etiket sabit tur adindan gelir
        c.execute("""UPDATE core.intents SET constraints = jsonb_set(constraints, '{matrix}', '{"action": "Satmak"}')
                      WHERE id = %s""", (iid,))
    await cl.post("/v1/chat", json={"message": "Telefonumu satmak istiyorum"})
    acts = [a for r in (await cl.get("/v1/me")).json()["roles"] for a in r["actions"]]
    assert {a["label"] for a in acts} <= set(kind_labels().values())
    assert next(a for a in acts if a["label"] == "Satış")["count"] == 2


async def test_published_listing_has_path_url_and_preview(client):
    from app.main import app
    seller = await _guest(client)
    sid = await _to_pick(seller, "Arabamı satmak istiyorum")
    await seller.post(f"/v1/jobs/{sid}/visibility", json={"on": True, "accept_terms": True})
    v = (await seller.get(f"/v1/jobs/{sid}/match")).json()["visibility"]
    lid = v["listing_id"]
    assert v["url"] == f"https://test/is/{lid}"
    own = (await seller.get(f"/v1/listings/{lid}")).json()["listing"]
    assert own["own_intent_id"] == sid
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as bot:
        # Onizleme botu: oturum yok, sayfa sunucuda baslik ve ozetle gelir
        # aramaya acik yeni kayit (13.13 v1.25): kimlikli adres okunur adrese kalici yonlenir
        r = await bot.get(f"/is/{lid}")
        assert r.status_code == 301 and r.headers["location"].startswith("/is/arabami-satmak-istiyorum-")
        path = r.headers["location"]
        r = await bot.get(path)
        assert r.status_code == 200
        assert '<meta property="og:title" content="Arabamı satmak istiyorum – İlan' in r.text
        assert f'<meta property="og:url" content="https://test{path}">' in r.text
        pub = (await bot.get(f"/v1/listings/{lid}")).json()["listing"]
        assert pub["own_intent_id"] is None and "owner_id" not in pub and "+90" not in str(pub)
        # sahibin is sayfasi (niyet kimligi) ve bilinmeyen kimlik: genel sayfa, ozel bilgi yok
        r = await bot.get(f"/is/{sid}")
        assert r.status_code == 200 and "Arabamı" not in r.text
        assert (await bot.get("/is/abc")).status_code == 404   # ne kimlik ne okunur adres
        await seller.post(f"/v1/jobs/{sid}/visibility", json={"on": False})
        assert (await bot.get(f"/v1/listings/{lid}")).status_code == 404
        assert "Arabamı" not in (await bot.get(f"/is/{lid}")).text


async def test_unrouted_job_never_becomes_a_quote_request(client):
    """Sozlukteki hicbir yola baglanmayan is ("fatura kesmek") ozete ve "ustalardan teklif"e gitmez:
    yol yeniden sorulur, "Diger" yoktur; kullanici yol secince is o yolla surer."""
    from app.llm import client as llm
    from app.llm.base import LLMError

    class Broken:
        name, tier = "broken", 3

        async def complete_json(self, system, user, *, purpose):
            raise LLMError("broken: HTTP 503")

    llm.set_provider(Broken())
    try:
        await _unrouted(client)
    finally:
        llm.set_provider(None)


async def _unrouted(client):
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Bir şey lazım"})).json()
    iid, card = r["intent_id"], r["card"]
    assert any(c["id"] == "category" for c in card["components"])
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "category": {"state": "other", "other_text": "Fatura kesmek"}}})
    assert r.status_code == 200, r.text
    out = r.json()
    cat = next(c for c in out["card"]["components"] if c["id"] == "category")
    assert out["card"]["title"] != "Özet: doğru mu?" and cat.get("allow_other") is False
    assert "bağlayamadım" in out["reply"]
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["phase"] == "collect" and d["route"] == "unknown"
    # kullanici yolu secer: is o yolla ilerler
    r = await cl.post("/v1/cards/answer", json={"card_id": out["card"]["card_id"], "answers": {
        "category": {"value": "get_service"}}})
    assert r.status_code == 200, r.text
    assert (await cl.get(f"/v1/jobs/{iid}")).json()["route"] == "get_service"


async def test_llms_live_from_dictionaries(client):
    """llms metni sabit degil: resmi meslek kollari, belgeler ve urun siniflari veritabanindan, sayilar canli."""
    from app import llms
    llms._cache.clear()
    idx = (await client.get("/llms.txt")).text
    full = await client.get("/llms-full.txt")
    mes = (await client.get("/llms/meslekler.txt")).text
    assert (await client.get("/llms/yok.txt")).status_code == 404
    assert "/llms/urunler.txt" in idx and re.search(r"meslekler\.txt\): \d+ kayıt", idx)
    assert full.status_code == 200 and len(full.text.split()) > 20000
    assert "Kerestecilik" in mes and "Kereste imalatı" in mes
    llms._cache.clear()


async def test_equation_roles_from_occupation_dictionary(client):
    """Rol satirinin secenekleri resmi meslek sozlugunden: sektor ve altinda meslek kollari (kodda liste yok)."""
    from app import equation
    equation._cache.clear()
    d = (await client.get("/v1/equation")).json()
    kids = {k["label"] for s in d["roles"] for k in s["kids"]}
    assert len(d["roles"]) >= 10 and "Kerestecilik" in kids
    equation._cache.clear()


async def test_equation_life_roles_and_shared_roles(client):
    """Meslek olmayan roller sozlukten (096); en az 5 kiside kabul edilen rol ortak listeye girer, ozel nitelikli
    rol (dernek) ve esik alti rol girmez; kimin oldugu donmez."""
    from uuid import uuid4

    from app import equation

    def add(label: str, key: str, n: int, sensitive: bool = False) -> None:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            for _ in range(n):
                o = uuid4()
                c.execute("""INSERT INTO core.nodes (id, owner_id, kind, name, attributes, source)
                             VALUES (%s, %s, 'person', 'Test', '{}', 'system')""", (o, o))
                r = c.execute("""INSERT INTO core.nodes (owner_id, kind, name, attributes, source)
                                 VALUES (%s, 'role', %s, %s, 'test') RETURNING id""",
                              (o, key, psycopg.types.json.Jsonb({"label": label, "sensitive": sensitive}))).fetchone()[0]
                c.execute("""INSERT INTO core.edges (owner_id, source_id, target_id, role, status)
                             VALUES (%s, %s, %s, 'holds_role', 'active')""", (o, o, r))

    n = uuid4().hex[:6]   # ayni veritabaninda tekrar calisabilsin: her calismada yeni rol adlari
    ev, tekne = f"Ev arkadaşı {n}", f"Tekne sahibi {n}"
    add(ev, f"ev_arkadasi_{n}", 5)
    add(f"Dernek üyesi {n}", f"dernek_uyesi_{n}", 6)
    add(tekne, f"tekne_sahibi_{n}", 4)
    equation._cache.clear()
    d = (await client.get("/v1/equation")).json()
    groups = {g["label"]: [k["label"] for k in g["kids"]] for g in d["roles"]}
    assert "Ev sahibi" in groups["Ev ve aile"] and "Öğrenci" in groups["Eğitim"]
    shared = groups.get("Kullanıcıların rolleri", [])
    assert ev in shared and f"Dernek üyesi {n}" not in shared and tekne not in shared
    assert list(groups)[-1] != "Kullanıcıların rolleri"   # meslek sektorleri sonda
    equation._cache.clear()


async def test_landing_content_sits_inside_home_under_equation(client):
    """Giris sayfasinin icerigi uygulamanin ustune tasmaz: ana ekranin icinde, denklemin altinda; tur ve konum
    denkleme data-* ile gelir."""
    t = (await client.get("/samsun/elektrik")).text
    assert t.index('id="eq"') < t.index('<article id="ssr"') < t.index('<main id="job"')
    assert 'data-type="elektrik" data-city="Samsun"' in t


async def test_landing_lists_guide_businesses_without_contact(client):
    """Rehberdeki (acik veri) uye olmayan isletmeler giris sayfasinda: ad, tur, isletmenin yayimladigi telefon ve
    adres; kaynak ve lisans yazilir, sahibi sayfasini acabilir ya da kaldirilmasini ister."""
    from uuid import uuid4
    n = uuid4().hex[:6]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        src = c.execute("""SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source'
                            AND name = 'overture_places'""").fetchone()[0]
        c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref,
                                             source_confidence, city, district, attributes)
                     VALUES (%s, 'provider', %s, 'public', 'active', 'overture', %s, 0.9, 'Sinop', 'Boyabat', %s)""",
                  (src, f"Işık Elektrik {n}", f"ov-{n}",
                   psycopg.types.json.Jsonb({"category": "electrician", "categories": ["electrician"],
                                             "phone": f"+90555{int(n, 16) % 10**7:07d}", "phone_mobile": True,
                                             "address": "Cumhuriyet Cad. 12"})))
    t = (await client.get("/sinop/boyabat/elektrik")).text
    assert f"Işık Elektrik {n}" in t and "rehberdeki işletmeler" in t and "Overture Maps Foundation" in t
    assert f'href="tel:+90555{int(n, 16) % 10**7:07d}"' in t and "Cumhuriyet Cad. 12" in t
    desc = t.split('<meta name="description" content="')[1].split('"')[0]   # Google: firma adi var, telefon ve adres yok
    assert f"Işık Elektrik {n}" in desc and "+90" not in desc and "Cumhuriyet" not in desc
    assert t.count("tel:+90") == t.count('<span data-nosnippet><a href="tel:+90')
    assert 'href="/iletisim"' in t and "Sayfanı aç" in t


async def test_guide_district_page_is_indexed_and_in_sitemap(client):
    """Rehberde isletmesi olan ilce sayfasi gercek icerik sayilir: dizine girer ve site haritasindadir (v1.26)."""
    from uuid import uuid4

    from app import directory
    n = uuid4().hex[:6]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        src = c.execute("""SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source'
                            AND name = 'overture_places'""").fetchone()[0]
        c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref,
                                             source_confidence, city, district, attributes)
                     VALUES (%s, 'provider', %s, 'public', 'active', 'overture', %s, 0.9, 'Kars', 'Sarıkamış', %s)""",
                  (src, f"Sarıkamış Elektrik {n}", f"ov-{n}",
                   psycopg.types.json.Jsonb({"category": "electrician", "categories": ["electrician"]})))
        c.execute("REFRESH MATERIALIZED VIEW core.place_pages")   # rehber yuklenince places_apply yeniler (110)
    directory._GUIDE_PATHS = None
    t = (await client.get("/kars/sarikamis/elektrik")).text
    assert '<meta name="robots" content="index, follow">' in t
    sm = (await client.get("/sitemap.xml")).text
    assert "/kars/sarikamis/elektrik</loc>" in sm
    directory._GUIDE_PATHS = None


async def test_sitemap_lists_only_pages_that_open(client):
    """Acik veride ilce yerine yazilan yer (Istanbuk, Etiler) haritaya girmez: harita kendi 404'umuzu Google'a vermesin."""
    from uuid import uuid4

    from app import directory
    from app.places import search
    n = uuid4().hex[:6]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        src = c.execute("""SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source'
                            AND name = 'overture_places'""").fetchone()[0]
        for i, d in enumerate(("İstanbuk", "Etiler", "Yokköy Sitesi", "Kadıköy")):
            c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref,
                                                 source_confidence, city, district, attributes)
                         VALUES (%s, 'provider', %s, 'public', 'active', 'overture', %s, 0.9, 'İstanbul', %s, %s)""",
                      (src, f"Harita Elektrik {n}", f"ov-{n}-{i}", d,
                       psycopg.types.json.Jsonb({"category": "electrician", "categories": ["electrician"]})))
        c.execute("REFRESH MATERIALIZED VIEW core.place_pages")
        c.execute("REFRESH MATERIALIZED VIEW core.place_areas")
    directory._GUIDE_PATHS = search._AREAS = None
    try:
        r = await client.get("/istanbul/yokkoy-sitesi/elektrik")      # rehberde gecen, ilcesi bilinmeyen yer: il sayfasi
        assert r.status_code == 301 and r.headers["location"] == "/istanbul/elektrik"
        assert (await client.get("/istanbul/hic-olmayan-yer/elektrik")).status_code == 404
        sm = (await client.get("/sitemap.xml")).text
        at = [u.split("</loc>")[0].split("/", 3)[-1].split("/") for u in sm.split("<loc>")[1:]]
        three = [u for u in at if len(u) == 3]
        assert ["istanbul", "kadikoy", "elektrik"] in three and ["istanbul", "elektrik"] in at
        assert not [u for u in three if directory.resolve(*u) is None]
    finally:
        directory._GUIDE_PATHS = search._AREAS = None
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            c.execute("DELETE FROM core.nodes WHERE source_ref LIKE %s", (f"ov-{n}-%",))
            c.execute("RESET ROLE")
            c.execute("REFRESH MATERIALIZED VIEW core.place_pages")
            c.execute("REFRESH MATERIALIZED VIEW core.place_areas")


async def test_sitemap_reads_the_guide_once(client, monkeypatch):
    """Sunucu yeni acildiginda harita tur basina ayri tarama yapmaz; ayni anda gelen istekler tek okumayi paylasir.
    Ozet (110) yoksa rehber bir kez okunur, liste ayni kalir."""
    import asyncio

    from app import directory
    from app.db.pool import anon_tx
    types, seen = {t.key for t in directory.page_types()}, []
    real = directory.AsyncConnection.execute

    async def spy(self, q, *a, **k):
        if "place_pages" in str(q) or "jsonb_array_elements_text(n.attributes" in str(q):
            seen.append(str(q))
        return await real(self, q, *a, **k)

    async def once():
        async with anon_tx() as conn:
            return await directory.guide_paths(conn, types)

    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("REFRESH MATERIALIZED VIEW core.place_pages")
    monkeypatch.setattr(directory.AsyncConnection, "execute", spy)
    directory._GUIDE_PATHS = None
    got = await asyncio.gather(once(), once(), once())
    assert len(seen) == 1 and got[0] == got[1] == got[2]
    directory._GUIDE_PATHS = None
    monkeypatch.setattr(directory, "_PAGES", directory._PAGES.replace("place_pages", "place_pages_yok"))
    assert await once() == got[0]
    directory._GUIDE_PATHS = None


async def test_sitemap_is_cheap_and_shared(client, monkeypatch):
    """Harita sitenin geri kalanini bekletmez: adres basina butun turler yeniden cevrilmez, kurulan harita paylasilir."""
    from app import directory
    from app.api import routes
    from app.config import get_settings
    calls, real = [0], directory.part

    def part(x):
        calls[0] += 1
        return real(x)
    keys = [t.key for t in directory.page_types()]
    many = {directory.path("Samsun", f"İlçe {i}", keys[i % len(keys)]) for i in range(1000)}

    async def guide(conn, types):
        return set(many)
    monkeypatch.setattr(directory, "guide_paths", guide)
    monkeypatch.setattr(directory, "part", part)
    monkeypatch.setattr(get_settings(), "sitemap_seconds", 900)
    monkeypatch.setattr(routes, "_SITEMAP", None)
    one = (await client.get("/sitemap.xml")).text
    assert "/samsun/ilce-1/" in one and calls[0] < 60_000
    calls[0] = 0
    assert (await client.get("/sitemap.xml")).text == one and calls[0] == 0


async def test_sitemap_splits_into_index_when_large(client, monkeypatch):
    """Google bir haritada en cok 50.000 adres alir: sinir asilinca /sitemap.xml harita dizini olur."""
    from app.api import routes
    monkeypatch.setattr(routes, "SITEMAP_CHUNK", 1000)
    idx = (await client.get("/sitemap.xml")).text
    assert "<sitemapindex" in idx and "/sitemap/1.xml</loc>" in idx
    one = await client.get("/sitemap/1.xml")
    assert one.status_code == 200 and one.text.count("<url>") == 1000
    assert (await client.get("/sitemap/999.xml")).status_code == 404


async def test_dictionary_types_open_pages_but_stay_out_of_lists(client):
    """Resmi meslek kollari ve urun siniflari tur (111): sayfasi acilir ama icerik yokken dizine ve site haritasina
    girmez, ana ekranin tur listelerinde kalabalik yapmaz; yazinca bulunur."""
    from app import catalog, directory, equation
    from app.db.pool import anon_tx
    async with anon_tx() as conn:
        await catalog.refresh(conn)      # sunucu acilista katalogu veritabanindan okur (main._load_catalog)
    try:
        await _dictionary_types_checks(client, catalog, directory, equation)
    finally:
        catalog._current = catalog._SEED
        equation._cache.clear()


async def _dictionary_types_checks(client, catalog, directory, equation):
    keys = {t.key for t in directory.page_types()}
    assert "manavlik" in keys and "manavlik" not in {t.key for t in directory.listed_types()}
    assert any(t.key == "manavlik" for t in catalog.matches("mahallede iyi bir manav arıyorum"))
    r = await client.get("/samsun/manavlik")
    assert r.status_code == 200 and "noindex, follow" in r.text and 'data-type-label="Manavlık"' in r.text
    c = await client.get("/turkiye/manavlik")
    assert c.status_code == 200 and "noindex, follow" in c.text
    sm = (await client.get("/sitemap.xml")).text
    assert "/samsun/manavlik<" not in sm and "/turkiye/manavlik<" not in sm and "/samsun/elektrik</loc>" in sm
    equation._cache.clear()
    d = (await client.get("/v1/equation")).json()
    assert "manavlik" not in {t["key"] for t in d["all_types"]}
    assert "/turkiye/manavlik" not in (await client.get("/")).text
