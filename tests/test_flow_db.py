"""Uctan uca Dilim 1 akisi, gercek PostgreSQL 18 + pgvector uzerinde.

Calistirmak icin (001_core.sql yuklenmis bos bir veritabani):
  N3_TEST_ADMIN_URL=postgresql://postgres@/n3_dev?host=/var/run/postgresql&port=5436 \
  N3_TEST_API_PASSWORD=test_sifre pytest tests/test_flow_db.py
Ortam degiskeni yoksa test atlanir. Test sonunda kendi verisini silmez (yalnizca
benzersiz misafir kullanicilar olusturur); ayri bir test veritabani kullanin.
"""
import os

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
    monkeypatch.setenv("N3_DEV_ALLOW_UNVERIFIED_L2", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    from app import ratelimit
    from app.db import pool
    from app.llm import client as llm
    from app.main import app
    ratelimit.reset()
    llm.set_provider(None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as cl:
        yield cl
    await pool.close_pool()
    get_settings.cache_clear()


async def _guest(cl):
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
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "samsun-atakum", "radius": 10}},
        "note": {"value": "Kombi su akıtıyor"}}})
    assert r.status_code == 200, r.text
    confirm = r.json()["card"]
    assert confirm["components"][0]["type"] == "confirm"
    shared = {f["id"]: f["shared"] for f in confirm["components"][0]["summary_fields"]}
    assert shared == {"urgency": True, "area": True, "note": False}  # serbest metin paylasilmaz

    # ayni kart iki kez cevaplanamaz
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "x", "radius": 10}}}})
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
        assert (await esnaf.get(f"/q/{token}")).status_code == 404

    # 6) karsilastirma karti: dogrulanmamis etiketli
    r = await cl.get(f"/v1/intents/{intent_id}/quotes")
    assert r.status_code == 200, r.text
    comp = next(c for c in r.json()["card"]["components"] if c["type"] == "comparison")
    q = comp["quotes"][0]
    assert q["price"] == 1500 and q["provider"] == "Ahmet Usta" and q["verified"] is False

    # 7) veritabani izleri: ham telefon saklanmadi, model cagrisi kaydedildi
    with psycopg.connect(ADMIN) as c:
        dump = c.execute("SELECT string_agg(payload::text, ' ') FROM core.events WHERE intent_id = %s",
                         (intent_id,)).fetchone()[0]
        assert "0532 111" not in dump and "[telefon]" in dump
        nodes = c.execute("SELECT attributes::text FROM core.nodes WHERE kind='provider_contact' AND name='Ahmet Usta'").fetchall()
        assert nodes and all("5324445566" not in n[0] for n in nodes)
        n = c.execute("SELECT count(*) FROM core.llm_calls WHERE intent_id = %s OR (intent_id IS NULL AND purpose='intent_parse')",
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
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "a", "radius": 5}}}})
    c2 = r.json()["card"]
    await cl.post("/v1/cards/answer", json={"card_id": c2["card_id"], "action": "confirm", "answers": {"ok": {"value": True}}})
    r = await cl.post(f"/v1/intents/{body['intent_id']}/providers",
                      json={"contacts": [{"name": "Y", "phone": "05321112233"}]})
    assert r.status_code == 403
    assert "telefon doğrulaması" in r.json()["detail"]
