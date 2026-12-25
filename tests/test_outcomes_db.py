"""Sonuc kaydi (030): teklif secimi, "ne oldu?" karti ve kapatma isi sonucla bitirir.

Gercek PostgreSQL 18 ister (030 yuklu): N3_TEST_ADMIN_URL tanimli degilse atlanir (bkz. test_flow_db.py).
"""
from urllib.parse import unquote

import httpx
import psycopg

from app import actions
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


async def test_pick_quote_starts_match_and_both_sides_close_it(client):
    """Teklif secimi isi kapatmaz (035): adimlar islem sozlugunden, iki tarafin onayiyla ilerler (7.10)."""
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
    res = body["result"]
    assert body["card"] is None and "Ahmet Usta ile devam ediyorsun" in body["reply"]
    st = res["match"]
    assert [x["id"] for x in st["steps"]] == ["agree", "done"] and st["current"] == "agree"
    assert st["steps"][0]["requester"] is True and st["steps"][0]["provider"] is False  # secim = talep edenin onayi
    assert res["link"].split("/q/")[1] and res["wa"].startswith("https://wa.me/?text=")
    mtoken = res["link"].rsplit("/q/", 1)[1]

    # is suruyor: listede, asama 'fulfil', plan adimlari islem sozlugunden
    j = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert j["phase"] == "fulfil" and j["match"]["current"] == "agree"
    assert any(p["label"].startswith("Anlaşma (onay bekleniyor: Ahmet Usta)") and p["status"] == "now" for p in j["plan"])
    # ikinci secim yok
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                 "answers": {"pick": {"value": qid}, "ack": {"value": True}}})
    assert r.status_code == 409
    # talep eden esnafin adimini onaylayamaz; sirasi gelmeyen adim da onaylanmaz
    assert (await cl.post(f"/v1/jobs/{intent_id}/steps/done")).status_code == 409

    async with httpx.AsyncClient(transport=client._transport, base_url="https://test") as esnaf:
        v = (await esnaf.get(f"/q/{mtoken}")).json()["match"]
        assert v["current"] == "agree" and v["can_decline"] is True and v["quote"]["price"] == 1500
        assert "owner_id" not in str(v) and "phone" not in str(v)
        r = await esnaf.post(f"/q/{mtoken}/step", json={"step": "agree", "decision": "confirm"})
        assert r.status_code == 200, r.text
        assert r.json()["match"]["current"] == "done" and r.json()["match"]["can_decline"] is False
        # onaylanan eslesme reddedilemez
        r = await esnaf.post(f"/q/{mtoken}/step", json={"step": "done", "decision": "decline"})
        assert r.status_code == 409

    # son adim: iki taraf da onaylayinca is kapanir
    r = await cl.post(f"/v1/jobs/{intent_id}/steps/done")
    assert r.status_code == 200, r.text
    assert r.json()["state"]["complete"] is False and "onay bekleniyor: Ahmet Usta" in r.json()["reply"]
    async with httpx.AsyncClient(transport=client._transport, base_url="https://test") as esnaf:
        r = await esnaf.post(f"/q/{mtoken}/step", json={"step": "done", "decision": "confirm"})
        assert r.status_code == 200, r.text and "iş kapandı" in r.json()["message"]
        assert (await esnaf.get(f"/q/{mtoken}")).json()["match"]["closed"] is True

    # sonuclanan is salt okunur acilir: sonuc, denklem; kart ve plan yok
    d = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert d["closed"] is True and d["card"] is None and d["plan"] == []
    assert d["result"]["outcome"] == "quote_selected" and d["result"]["matched"] is True
    assert d["equation"]["result"] == d["result"]["label"] == actions.get("get_service").result
    with psycopg.connect(ADMIN) as c:
        state, result = c.execute("SELECT state, result FROM core.intents WHERE id = %s", (intent_id,)).fetchone()
        assert state == "closed" and result["outcome"] == "quote_selected" and result["declared_by"] == "both"
        assert result["quote"]["provider"] == "Ahmet Usta" and result["quote"]["price"] == 1500
        assert result["steps"] == ["agree", "done"]
        n = c.execute("SELECT count(*) FROM core.auth_tokens WHERE intent_id = %s AND revoked_at IS NULL AND used_at IS NULL "
                      "AND NOT ('match_step' = ANY (scopes))", (intent_id,)).fetchone()[0]
        assert n == 0


async def test_provider_decline_returns_job_to_quotes(client):
    cl = await _guest(client)
    intent_id = await _job_with_quote(cl, client._transport)
    card = (await cl.get(f"/v1/intents/{intent_id}/quotes")).json()["card"]
    qid = next(c for c in card["components"] if c["type"] == "comparison")["quotes"][0]["id"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                 "answers": {"pick": {"value": qid}, "ack": {"value": True}}})
    first = r.json()["result"]["link"].rsplit("/q/", 1)[1]
    # baglanti yenilenince eskisi gecersiz olur
    r = await cl.post(f"/v1/jobs/{intent_id}/match/link")
    assert r.status_code == 200, r.text
    mtoken = r.json()["link"].rsplit("/q/", 1)[1]
    async with httpx.AsyncClient(transport=client._transport, base_url="https://test") as esnaf:
        assert (await esnaf.get(f"/q/{first}")).status_code == 404
        r = await esnaf.post(f"/q/{mtoken}/step", json={"step": "agree", "decision": "decline"})
        assert r.status_code == 200, r.text
        assert (await esnaf.get(f"/q/{mtoken}")).status_code == 404
    j = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert j["phase"] == "awaiting_quotes" and j["match"] is None and j["quotes"] == 1
    # talep eden yeniden secebilir, sonra kendisi birakabilir
    card = (await cl.get(f"/v1/intents/{intent_id}/quotes")).json()["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                 "answers": {"pick": {"value": qid}, "ack": {"value": True}}})
    assert r.status_code == 200, r.text
    assert (await cl.post(f"/v1/jobs/{intent_id}/match/leave")).status_code == 200
    assert (await cl.get(f"/v1/jobs/{intent_id}")).json()["phase"] == "awaiting_quotes"


async def test_outcome_card_and_close_write_result(client):
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    a = r.json()["intent_id"]
    r = await cl.post("/v1/chat", json={"message": "Bisikletimi satmak istiyorum"})
    b = r.json()["intent_id"]
    assert a and b and a != b

    # denklem: islem ve sonuc adlari sozluklerden gelir; misafir giris/kayit dugmelerini gorur
    eq = (await cl.get(f"/v1/jobs/{a}")).json()["equation"]
    assert eq["action"] == "Hizmet almak" and "Vazgeçtim" in eq["outcomes"] and "Platform dışında hallettim" in eq["outcomes"]
    r = (await cl.get("/v1/jobs")).json()
    assert r["viewer"] == {"verified": False} and r["done"] == []
    # "Ne yapalim?" fiilleri islem sozlugunden (yalniz sohbetten acilan talep yollari), ornekler veriden
    verbs = [x["label"] for x in r["starts"]["actions"]]
    assert "Hizmet almak" in verbs and "Plan yapmak" in verbs and "İşletme sayfası kurmak" not in verbs
    assert r["starts"]["examples"]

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

    # sol kenardaki "Sonuçlandı": kapanan isler sonucun sozlukteki adiyla, en yenisi ustte
    r = (await cl.get("/v1/jobs")).json()
    assert [(d["intent_id"], d["label"]) for d in r["done"]] == [(b, "Vazgeçtim"), (a, "Platform dışında hallettim")]
    assert {j["intent_id"] for j in r["jobs"]}.isdisjoint({a, b})
    assert "done" not in (await cl.get("/v1/jobs?archived=true")).json()

    # sonuclanan is salt okunur acilir; sohbeti silinen is bulunmaz
    d = (await cl.get(f"/v1/jobs/{a}")).json()
    assert d["closed"] is True and d["result"]["label"] == "Platform dışında hallettim"
    assert d["equation"]["action"] == "Hizmet almak" and d["equation"]["result"] == "Platform dışında hallettim"
    r = await cl.post(f"/v1/jobs/{b}/erase", json={})
    assert r.status_code == 200, r.text
    assert (await cl.get(f"/v1/jobs/{b}")).status_code == 404
    assert [d["intent_id"] for d in (await cl.get("/v1/jobs")).json()["done"]] == [a]

    with psycopg.connect(ADMIN) as c:
        rows = dict(c.execute("SELECT id::text, state || ':' || (result ->> 'outcome') FROM core.intents WHERE id IN (%s, %s)",
                              (a, b)).fetchall())
        assert rows == {a: "closed:agreed_offline", b: "cancelled:gave_up"}
        kinds = [k for (k,) in c.execute("SELECT payload ->> 'outcome' FROM core.events WHERE kind = 'intent_closed' "
                                         "AND intent_id IN (%s, %s) ORDER BY created_at", (a, b)).fetchall()]
        assert kinds == ["agreed_offline", "gave_up"]


async def test_success_carries_the_name_of_the_action(client):  # noqa: F811
    cl = await _guest(client)
    # basarili kapanis islemin kendi adini tasir (109): kartta ve kayitta "Satıldı", baska islemin genel cumlesi degil
    own = actions.get("sell_asset").result
    r = await cl.post("/v1/chat", json={"message": "Kanepemi satmak istiyorum"})
    s = r.json()["intent_id"]
    outs = (await cl.get(f"/v1/jobs/{s}")).json()["equation"]["outcomes"]
    assert outs[0] == own and len(outs) == len(set(outs))
    card = (await cl.get(f"/v1/jobs/{s}/outcome")).json()["card"]
    opts = {o["id"]: o["label"] for o in next(c for c in card["components"] if c["id"] == "outcome")["options"]}
    assert opts["agreed_platform"] == own and opts["agreed_offline"] == "Platform dışında hallettim"
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {"outcome": {"value": "agreed_platform"}}})
    assert r.status_code == 200 and r.json()["result"]["label"] == own, r.text
    d = (await cl.get(f"/v1/jobs/{s}")).json()
    assert d["result"] == {**d["result"], "outcome": "agreed_platform", "label": own} and d["equation"]["result"] == own
