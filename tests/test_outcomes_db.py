"""Sonuc kaydi (030): teklif secimi, "ne oldu?" karti ve kapatma isi sonucla bitirir.

Gercek PostgreSQL 18 ister (030 yuklu): N3_TEST_ADMIN_URL tanimli degilse atlanir (bkz. test_flow_db.py).
"""
from urllib.parse import unquote

import httpx
import psycopg

from tests.test_flow_db import (  # noqa: F401  (fikstur ve atlama kurali)
    ADMIN,
    _guest,
    client,
    pytestmark,
)


async def _job_with_quote(cl, transport):
    r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})
    assert r.status_code == 200, r.text
    intent_id, card = r.json()["intent_id"], r.json()["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "samsun-atakum", "district": "Atakum", "radius": 10}}}})
    assert r.status_code == 200, r.text
    r = await cl.post("/v1/cards/answer", json={"card_id": r.json()["card"]["card_id"], "action": "confirm",
                                                 "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    r = await cl.post(f"/v1/intents/{intent_id}/providers",
                      json={"contacts": [{"name": "Ahmet Usta", "phone": "0 (532) 444 55 66"}]})
    assert r.status_code == 200, r.text
    token = unquote(r.json()["links"][0]["wa_link"]).split("buradan iletebilirsiniz: ")[1].rsplit("/q/", 1)[1]
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as esnaf:
        pcard = (await esnaf.get(f"/q/{token}")).json()["card"]
        r = await esnaf.post(f"/q/{token}", json={"card_id": pcard["card_id"],
                                                  "answers": {"price": {"value": 1500}, "when": {"value": "today"}}})
        assert r.status_code == 200, r.text
    return intent_id


async def test_pick_quote_closes_job_with_result(client):
    cl = await _guest(client)
    intent_id = await _job_with_quote(cl, client._transport)

    r = await cl.get(f"/v1/intents/{intent_id}/quotes")
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    comp = next(c for c in card["components"] if c["type"] == "comparison")
    assert comp["required"] is True and card["actions"][0]["kind"] == "confirm"
    assert any(c["id"] == "ack" for c in card["components"])  # dogrulanmamis teklif: uyari onayi
    qid = comp["quotes"][0]["id"]
    # vekil tek oneriyle gelir: cekirdek kurali, gerekce teklifin kendi verisinden; son soz kullanicida
    assert comp["highlight"] == qid and comp["reason"].startswith("Şimdilik tek teklif bu: 1.500 TL")
    assert card["actions"][0]["label"] == "Ahmet Usta ile devam"

    # uyari onaylanmadan dogrulanmamis teklif secilemez (Anayasa 14.4); kart yanmaz
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                 "answers": {"pick": {"value": qid}, "ack": {"value": False}}})
    assert r.status_code == 422, r.text
    card = (await cl.get(f"/v1/intents/{intent_id}/quotes")).json()["card"]

    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                 "answers": {"pick": {"value": qid}, "ack": {"value": True}}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["card"] is None and "Ahmet Usta" in body["reply"] and "1.500 TL" in body["reply"]
    res = body["result"]
    assert res["outcome"] == "quote_selected" and res["matched"] is True
    assert res["quote"]["price"] == 1500 and res["quote"]["verified"] is False

    # is kapandi: listede yok, ikinci secim olmaz
    assert (await cl.get(f"/v1/jobs/{intent_id}")).status_code == 404
    assert all(j["intent_id"] != intent_id for j in (await cl.get("/v1/jobs")).json()["jobs"])
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                 "answers": {"pick": {"value": qid}, "ack": {"value": True}}})
    assert r.status_code == 409

    with psycopg.connect(ADMIN) as c:
        state, result = c.execute("SELECT state, result FROM core.intents WHERE id = %s", (intent_id,)).fetchone()
        assert state == "closed" and result["quote"]["provider"] == "Ahmet Usta"
        n = c.execute("SELECT count(*) FROM core.auth_tokens WHERE intent_id = %s AND revoked_at IS NULL AND used_at IS NULL",
                      (intent_id,)).fetchone()[0]
        assert n == 0


async def test_outcome_card_and_close_write_result(client):
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    a = r.json()["intent_id"]
    r = await cl.post("/v1/chat", json={"message": "Bisikletimi satmak istiyorum"})
    b = r.json()["intent_id"]
    assert a and b and a != b

    r = await cl.get(f"/v1/jobs/{a}/outcome")
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    sel = next(c for c in card["components"] if c["id"] == "outcome")
    keys = [o["id"] for o in sel["options"]]
    assert "quote_selected" not in keys and "agreed_offline" in keys and "gave_up" in keys

    # bilinmeyen sonuc kartta yok: reddedilir
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {"outcome": {"value": "uydurma"}}})
    assert r.status_code == 422
    card = (await cl.get(f"/v1/jobs/{a}/outcome")).json()["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"],
                                                 "answers": {"outcome": {"value": "agreed_offline"}}})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["outcome"] == "agreed_offline" and r.json()["result"]["on_platform"] is False

    # "Bu isi kapat" = Vazgectim sonucu
    r = await cl.post(f"/v1/jobs/{b}/close", json={})
    assert r.status_code == 200, r.text
    assert (await cl.post(f"/v1/jobs/{b}/close", json={})).status_code == 404

    with psycopg.connect(ADMIN) as c:
        rows = dict(c.execute("SELECT id::text, state || ':' || (result ->> 'outcome') FROM core.intents WHERE id IN (%s, %s)",
                              (a, b)).fetchall())
        assert rows == {a: "closed:agreed_offline", b: "cancelled:gave_up"}
        kinds = [k for (k,) in c.execute("SELECT payload ->> 'outcome' FROM core.events WHERE kind = 'intent_closed' "
                                         "AND intent_id IN (%s, %s) ORDER BY created_at", (a, b)).fetchall()]
        assert kinds == ["agreed_offline", "gave_up"]
