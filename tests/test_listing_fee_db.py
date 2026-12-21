"""Satan tarafin akisi uctan uca (072): kalan ayrintilar karti, tek fiyat, yaricapsiz konum, konut turu ve yayindan
once ilan ucreti (fiyat kapaliyken ucretsiz; acikken kredi yetmezse, tutar degismisse ya da onaylanmadiysa yayin yok;
odenen sure icinde yeniden yayin ucretsiz)."""
import json
import re
import secrets

import psycopg
import pytest

from tests.test_credit_db import client  # noqa: F401
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_sponsored_db import _topup

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
FEE = 3000


def _price(status: str, rule: dict | None = None):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = %s, attributes = attributes || jsonb_build_object('version', 1, 'rule', %s::jsonb)
                      WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee'""",
                  (status, json.dumps(rule or {"kind": "fixed", "amount_kurus": FEE})))


async def _sell(cl, price_answer):
    """Evimi satmak: modelin karti -> kalan ayrintilar -> ozet. Donus (is, ozet satirlari)."""
    b = (await cl.post("/v1/chat", json={"message": "Evimi satmak istiyorum"})).json()
    card = b["card"]
    loc = next(c for c in card["components"] if c["type"] == "location")
    assert loc["radius_options"] == []
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "this_week"}, "area": {"value": {"area_id": "İstanbul", "district": "Fatih"}}}})
    d = r.json()["card"]
    ids = {c["id"]: c for c in d["components"]}
    assert ids["cevre"]["type"] == "multi_select" and ids["fiyat"]["type"] == "number" and ids["fiyat"]["later_label"]
    r = await cl.post("/v1/cards/answer", json={"card_id": d["card_id"], "answers": {
        "cevre": {"value": ["okul", "market"]}, "fiyat": price_answer}})
    assert r.status_code == 200, r.text
    conf = r.json()["card"]
    rows = {x["label"]: x["value"] for x in next(c for c in conf["components"] if c["type"] == "confirm")["summary_fields"]}
    r = await cl.post("/v1/cards/answer", json={"card_id": conf["card_id"], "action": "confirm", "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    return b["intent_id"], rows


async def _verify(cl):
    """Bu oturumun telefonunu dogrular (misafir ayni hesapla devam eder)."""
    num = "05" + "".join(str(secrets.randbelow(10)) for _ in range(9))
    assert (await cl.post("/v1/phone/start", json={"phone": num})).status_code == 200
    code = re.search(r"kodunuz: (\d{6})", cl.sms.sent[-1][1]).group(1)
    assert (await cl.post("/v1/phone/verify", json={"code": code})).status_code == 200


async def _vis(cl, iid):
    return (await cl.get(f"/v1/jobs/{iid}/match")).json()["visibility"]


async def test_free_until_price_opens(client):  # noqa: F811
    _price("proposed")
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, rows = await _sell(cl, {"state": "skipped"})
    assert rows["Fiyat"] == "Fiyatı sonra konuşalım" and rows["Çevresindeki kolaylıklar"] == "Okul, Market"
    assert "km" not in " ".join(rows.values()) and "ücretsiz" in rows["İlan ücreti"]
    v = await _vis(cl, iid)
    assert v["fee"]["state"] == "free" and v["preview"]["fields"][0] == {"label": "Fiyat", "value": "Fiyatı sonra konuşalım"}
    plan = (await cl.get(f"/v1/jobs/{iid}")).json()["plan"]
    assert [p["status"] for p in plan] == ["done", "done", "done", "done", "now", "next"]
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    with psycopg.connect(ADMIN) as c:
        t = c.execute("""SELECT i.constraints ->> 'type', n.attributes ->> 'type' FROM core.intents i
                           JOIN core.nodes n ON n.id::text = i.constraints ->> 'listing_id' WHERE i.id = %s""", (iid,)).fetchone()
    assert t == ("konut", "konut")


async def test_fee_paid_before_publish(client):  # noqa: F811
    _price("active", {"kind": "by_key", "field": "type_key", "amounts": {"gayrimenkul": FEE}, "default_kurus": None})
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, rows = await _sell(cl, {"value": 3500000})
    assert rows["Fiyat"] == "3.500.000 TL" and rows["İlan ücreti"].startswith("30 TL")
    v = await _vis(cl, iid)
    assert v["preview"]["fields"][0]["value"] == "3.500.000 TL"
    assert v["fee"]["state"] == "due" and v["fee"]["amount_kurus"] == FEE and not v["fee"]["enough"]
    assert v["fee"]["topup_open"] and v["fee"]["package_kurus"]
    pub = {"on": True, "accept_terms": True}
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json=pub)
    assert r.status_code == 402 and not (await _vis(cl, iid))["on"]          # tutar onaylanmadan yayin yok
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE})
    assert r.status_code == 403 and r.headers["X-N3-Need"] == "phone"        # misafir: once telefon
    await _verify(cl)
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE})
    assert r.status_code == 402 and not (await _vis(cl, iid))["on"]          # kredi yetmiyor
    await _topup(cl, 10000)
    assert (await _vis(cl, iid))["fee"]["enough"]
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE - 1})
    assert r.status_code == 409 and not (await _vis(cl, iid))["on"]          # fiyat degismis
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE})
    assert r.status_code == 200, r.text

    async def left():
        return (await cl.get("/v1/credit")).json()["available_kurus"]
    assert await left() == 10000 - FEE and (await _vis(cl, iid))["fee"] is None
    # Yayindakini guncellemek ve odenen sure icinde yeniden yayinlamak ucretsiz
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True})).status_code == 200
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": False})).status_code == 200
    f = (await _vis(cl, iid))["fee"]
    assert f["state"] == "paid" and f["paid_until"]
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True})).status_code == 200
    assert await left() == 10000 - FEE
