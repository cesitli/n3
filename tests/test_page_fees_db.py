"""Sayfa yayini ve randevu formu iki ayri ucret kalemi (082): fiyat acilana kadar ucretsiz; form odenmeden sayfa yayinda
ama formsuz; ucret krediden ya da dogrudan odemeyle; baska ucretin parasi formu acmaz."""
import json
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from tests.test_booking_db import SETUP
from tests.test_credit_db import client  # noqa: F401
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_listing_fee_db import _callback, _pay, _q, _verify
from tests.test_sponsored_db import _topup

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
FORM, PAGE = 4000, 7000
KEYS = {"booking_form": FORM, "page_publish": PAGE}


def _price(key: str, on: bool, kurus: int | None = None):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = %s, attributes = attributes || jsonb_build_object('version', 1, 'rule', %s::jsonb)
                      WHERE owner_id IS NULL AND kind = 'price' AND name = %s""",
                  ("active" if on else "proposed", json.dumps({"kind": "fixed", "amount_kurus": kurus or KEYS[key]}), key))


@pytest.fixture(autouse=True)
def closed():
    if not _q("SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'price' AND name = 'booking_form'"):
        pytest.skip("082_page_fees.sql yuklu degil")
    for k in KEYS:
        _price(k, False)
    yield
    for k in KEYS:
        _price(k, False)


async def _start(cl) -> str:
    cl.cookies.clear()
    await _guest(cl)
    return (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]


async def _save(cl, iid, setup=SETUP, **kw):
    return await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": setup, "publish": True, "accept_terms": True, **kw})


async def _face(cl, lid):
    r = await cl.get(f"/v1/listings/{lid}")
    assert r.status_code == 200, r.text
    return r.json()["listing"]


async def _slots(cl, lid):
    return (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Fön"})).status_code


async def _form(cl, iid):
    return (await cl.get(f"/v1/jobs/{iid}/booking")).json()["fees"]["form"]


def _attrs(lid):
    return _q("SELECT attributes FROM core.nodes WHERE id = %s", lid)[0][0]


async def test_free_until_a_price_opens_and_open_forms_stay(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    f = (await cl.get(f"/v1/jobs/{iid}/booking")).json()["fees"]
    assert f["page"]["state"] == f["form"]["state"] == "free"
    r = await _save(cl, iid)
    assert r.status_code == 200 and r.json()["form_locked"] is False, r.text
    lid = r.json()["listing_id"]
    assert (await _face(cl, lid))["booking"] and "form_until" not in _attrs(lid)
    _price("booking_form", True)
    _price("page_publish", True)
    assert (await _save(cl, iid)).status_code == 200                     # yayindaki sayfayi duzenlemek ucret istemez
    assert (await _form(cl, iid))["state"] == "open" and await _slots(cl, lid) == 200


async def test_page_is_live_but_form_waits_for_the_fee(client):  # noqa: F811
    _price("booking_form", True)
    cl = client
    iid = await _start(cl)
    r = await _save(cl, iid)
    assert r.status_code == 200 and r.json()["published"] and r.json()["form_locked"], r.text
    lid = r.json()["listing_id"]
    face = await _face(cl, lid)
    assert "booking" not in face and "booking" not in face["business"]["capabilities"] and face["business"]["offerings"]
    assert not any(b["type"] == "booking" for b in face["screen"]["blocks"])
    assert await _slots(cl, lid) == 404
    day = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    ask = {"services": ["Fön"], "day": day, "time": "10:00", "name": "Ali", "phone": "05321234567", "consent": True}
    f = await _form(cl, iid)
    assert f["locked"] and f["state"] == "due" and f["amount_kurus"] == FORM and not f["enough"]
    await _verify(cl)
    assert (await cl.post(f"/v1/listings/{lid}/book", json=ask)).status_code in (404, 409)
    url = f"/v1/jobs/{iid}/booking/form"
    assert (await cl.post(url, json={})).status_code == 402              # tutar onaylanmadan
    assert (await cl.post(url, json={"expected_kurus": FORM})).status_code == 402   # kredi yok
    await _topup(cl, 10000)
    assert (await cl.post(url, json={"expected_kurus": FORM - 1})).status_code == 409
    r = await cl.post(url, json={"expected_kurus": FORM})
    assert r.status_code == 200, r.text
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 10000 - FORM
    assert await _slots(cl, lid) == 200 and (await _face(cl, lid))["booking"] and "form_locked" not in _attrs(lid)
    assert (await cl.post(url, json={"expected_kurus": FORM})).status_code == 409      # zaten acik: ikinci kez alinmaz
    # odenen sure icinde kaldirip yeniden yayinlamak ucretsiz
    assert (await cl.post(f"/v1/jobs/{iid}/booking/off", json={})).status_code == 200
    r = await _save(cl, iid)
    assert r.json()["form_locked"] is False and (await cl.get("/v1/credit")).json()["available_kurus"] == 10000 - FORM
    # suresi bitince form kapanir, sayfa kalir
    lid = r.json()["listing_id"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.nodes SET attributes = jsonb_set(attributes, '{form_until}', to_jsonb(now() - interval '1 minute')) WHERE id = %s", (lid,))
    assert "booking" not in await _face(cl, lid) and await _slots(cl, lid) == 409
    assert (await cl.post(f"/v1/listings/{lid}/book", json=ask)).status_code == 409
    assert (await _form(cl, iid))["locked"]


async def test_publish_and_open_the_form_from_credit(client):  # noqa: F811
    _price("booking_form", True)
    _price("page_publish", True)
    cl = client
    iid = await _start(cl)
    await _verify(cl)
    assert (await _save(cl, iid)).status_code == 402                     # sayfa ucreti gorulup onaylanmadan yayin yok
    await _topup(cl, 10000)
    r = await _save(cl, iid, fees=KEYS)
    assert r.status_code == 402 and not (await cl.get(f"/v1/jobs/{iid}/booking")).json()["published"]
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 10000      # ikisine yetmiyor: hicbiri alinmaz
    await _topup(cl, 10000)
    r = await _save(cl, iid, fees=KEYS)
    assert r.status_code == 200 and r.json()["form_locked"] is False, r.text
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 20000 - FORM - PAGE


async def test_pay_only_the_form_fee(client):  # noqa: F811
    _price("booking_form", True)
    cl = client
    iid = await _start(cl)
    lid = (await _save(cl, iid)).json()["listing_id"]
    await _verify(cl)
    v = (await cl.get(f"/v1/jobs/{iid}/pay")).json()
    assert v["fee"]["price_key"] == "booking_form" and v["fee"]["words"]["verb"] == "aç" and v["preview"]["title"] == "Deneme Kuaför"
    oid = (await _pay(cl, iid, FORM, method="card")).json()["merchant_oid"]
    # odeme beklerken sayfa duzenlendi: son hali acilir
    await _save(cl, iid, {**SETUP, "services": [*SETUP["services"], {"name": "Boya", "minutes": 60}]})
    assert await _slots(cl, lid) == 404
    await _callback(cl, oid, FORM)
    st = (await cl.get(f"/v1/credit/payments/{oid}")).json()
    assert st["published"] and "açık" in st["words"]["done"]
    face = await _face(cl, lid)
    assert [s["name"] for s in face["booking"]["services"]] == ["Saç kesimi", "Fön", "Boya"] and await _slots(cl, lid) == 200
    assert "booking" in face["business"]["capabilities"] and (await _form(cl, iid))["state"] == "open"
    assert (await _pay(cl, iid, FORM)).status_code == 409


async def test_pay_only_the_page_fee_then_the_form_stays_closed(client):  # noqa: F811
    _price("booking_form", True)
    _price("page_publish", True)
    cl = client
    iid = await _start(cl)
    await _verify(cl)
    assert (await _pay(cl, iid, PAGE)).status_code == 409                # once kaydet
    assert (await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": {**SETUP, "business_name": "Eski Ad"}})).status_code == 200
    oid = (await _pay(cl, iid, PAGE, method="card")).json()["merchant_oid"]
    assert (await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": SETUP})).status_code == 200   # odeme beklerken duzeltti
    await _callback(cl, oid, PAGE)
    v = (await cl.get(f"/v1/jobs/{iid}/booking")).json()
    assert v["published"] and v["fees"]["form"]["locked"] and v["fees"]["page"] is None
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["phase"] == "booking_live"
    face = await _face(cl, v["listing_id"])
    assert "booking" not in face and face["title"] == "Deneme Kuaför"
    assert _q("SELECT city, district FROM core.nodes WHERE id = %s", v["listing_id"])[0] == ("Samsun", "İlkadım")


async def test_late_form_payment_does_not_publish_an_unpaid_page(client):  # noqa: F811
    """Form ucreti beklerken sayfa kaldirildi ve sayfa ucretine gecildi: form parasi gelince sayfa bedava yayinlanmaz."""
    _price("booking_form", True)
    cl = client
    iid = await _start(cl)
    await _save(cl, iid)
    await _verify(cl)
    form = (await _pay(cl, iid, FORM, method="card")).json()["merchant_oid"]
    await cl.post(f"/v1/jobs/{iid}/booking/off", json={})
    _price("page_publish", True)
    assert (await _pay(cl, iid, PAGE, method="card")).status_code == 200
    await _callback(cl, form, FORM)
    assert not (await cl.get(f"/v1/credit/payments/{form}")).json()["published"]
    assert not (await cl.get(f"/v1/jobs/{iid}/booking")).json()["published"]
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == FORM      # para kredi olarak durur


async def test_same_words_do_not_jump_into_the_published_page(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    await _save(cl, iid)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.intents SET constraints = jsonb_set(constraints, '{first_message}', '"Nail art"') WHERE id = %s""", (iid,))
    r = (await cl.post("/v1/chat", json={"message": "Nail art"})).json()
    assert r["intent_id"] is None and r["resume"]["intent_id"] == iid and r["resume"]["page"] and "Deneme Kuaför" in r["reply"]
    r = (await cl.post("/v1/chat", json={"message": "Nail art", "new": True})).json()
    assert r["intent_id"] not in (None, iid)
