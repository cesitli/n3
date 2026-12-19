"""Hesap bilgileri: asamali toplama (029). Ortam: tests/test_flow_db.py."""
import pytest

from tests.test_auth_db import _account
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_phone_db import ADMIN, _guest, _me
from tests.test_phone_db import client  # noqa: F401,F811

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


async def test_signup_requirements_and_profile(client):
    cl = client
    await _guest(cl)
    r = (await cl.get("/v1/me/profile")).json()
    assert r["verified"] is False and r["values"] == {} and "name" in r["fields"]
    assert "tax_id" not in r["fields"]                    # kasa alani formda yok
    m = (await cl.get("/v1/me/requirements/signup")).json()
    assert {x["key"] for x in m["ask"]} >= {"phone", "password", "name"} and m["complete"] is False
    assert (await cl.post("/v1/me/profile", json={"name": "Ayşe Yılmaz"})).status_code == 403   # misafir yazamaz

    await _account(cl)
    m = (await cl.get("/v1/me/requirements/signup")).json()
    assert [x["key"] for x in m["ask"] if x["required"]] == ["name"]
    r = await cl.post("/v1/me/profile", json={"name": "  Ayşe   Yılmaz ", "city": "Samsun", "district": "Atakum"})
    assert r.status_code == 200, r.text
    m = (await cl.get("/v1/me/requirements/signup")).json()
    assert m["complete"] is True and m["ask"] == []
    p = (await _me(cl))["profile"]
    assert p["name"] == "Ayşe Yılmaz" and p["city"] == "Samsun"


async def test_profile_validation_and_vault(client):
    cl = client
    await _account(cl)
    assert (await cl.post("/v1/me/profile", json={"email": "olmaz"})).status_code == 422
    assert (await cl.post("/v1/me/profile", json={"email": "ayse@example.com"})).status_code == 200
    assert (await cl.post("/v1/me/profile", json={"iban": "TR000000000000000000000000"})).status_code == 409
    assert (await cl.post("/v1/me/profile", json={"rating": 5})).status_code == 422
    assert (await cl.post("/v1/me/profile", json={"billing": {"type": "kurumsal", "company": "ABC Ltd", "tax_office": "Atakum",
                                                                "tax_no": "123"}})).status_code == 422
    r = await cl.post("/v1/me/profile", json={
        "addresses": [{"label": "Ev", "line": "Atatürk Cd. No 1", "city": "Samsun", "district": "Atakum", "postal": "55200"}],
        "billing": {"type": "kurumsal", "company": "ABC Ltd", "tax_office": "Atakum", "tax_no": "1234567890"}})
    assert r.status_code == 200, r.text
    m = (await cl.get("/v1/me/requirements/order")).json()
    assert not [x for x in m["ask"] if x["required"]]
    assert {x["key"] for x in m["later"]} == {"payment_card"}
    pay = (await cl.get("/v1/me/requirements/payout")).json()
    assert {x["store"] for x in pay["later"]} == {"vault"}
    # bos metin siler
    await cl.post("/v1/me/profile", json={"email": ""})
    assert (await cl.get("/v1/me/profile")).json()["values"].get("email") is None


async def test_requirements_apply_by_data():
    """Rol ozel kod yok: hangi setin uygulanacagi applies_to verisinden."""
    from app.profile import _applies
    assert _applies({"applies_to": {"role": "*"}}, {"role": "kooperatif"})
    assert _applies({"applies_to": {"occupation": "esnaf_a01"}}, {"role": "kuafor", "occupation": "esnaf_a01"})
    assert not _applies({"applies_to": {"occupation": "esnaf_a01"}}, {"role": "kuafor"})
    assert not _applies({"applies_to": {"action": "order"}}, {"stage": "signup"})
