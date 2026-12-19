"""Telefon dogrulamasi uctan uca (001 + 006 yuklu PostgreSQL). Ortam: tests/test_flow_db.py ile ayni."""
import re

import pytest

from tests.test_flow_db import ADMIN, client as _client  # noqa: F401  (ayni fikstur)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture
async def client(monkeypatch, _client):  # noqa: F811
    from app.config import get_settings
    from app.sms import set_sms_provider
    from app.sms.console import ConsoleSms
    monkeypatch.setenv("N3_SMS_PROVIDER", "console")
    monkeypatch.setenv("N3_DEV_ALLOW_UNVERIFIED_L2", "false")
    get_settings.cache_clear()
    sms = ConsoleSms()
    set_sms_provider(sms)
    _client.sms = sms
    yield _client
    set_sms_provider(None)


def _phone():
    import secrets
    return "05" + "".join(str(secrets.randbelow(10)) for _ in range(9))


def _code(sms):
    return re.search(r"kodunuz: (\d{6})", sms.sent[-1][1]).group(1)


async def _guest(cl):
    cl.cookies.clear()
    r = await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    assert r.status_code == 200, r.text


async def _me(cl):
    r = await cl.get("/v1/me")
    assert r.status_code == 200, r.text
    return r.json()


async def test_verify_links_guest(client):
    cl = client
    await _guest(cl)
    me = await _me(cl)
    assert me["verified"] is False and me["guest_save"]["available"] is True

    num = _phone()
    r = await cl.post("/v1/phone/start", json={"phone": num})
    assert r.status_code == 200, r.text
    assert r.json()["masked"].endswith(num[-2:])
    # yanlis kod: deneme hakki azalir
    r = await cl.post("/v1/phone/verify", json={"code": "000000" if _code(cl.sms) != "000000" else "111111"})
    assert r.status_code == 400 and "deneme" in r.json()["detail"]
    # cabuk yeniden gonderim engellenir
    r = await cl.post("/v1/phone/start", json={"phone": num})
    assert r.status_code == 429
    r = await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})
    assert r.status_code == 200 and r.json()["status"] == "linked", r.text
    me = await _me(cl)
    assert me["verified"] is True and me["guest_save"] is None
    # ayni kod ikinci kez kullanilamaz
    r = await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})
    assert r.status_code == 410


async def test_too_many_wrong_codes(client):
    cl = client
    await _guest(cl)
    await cl.post("/v1/phone/start", json={"phone": _phone()})
    good = _code(cl.sms)
    bad = "123456" if good != "123456" else "654321"
    for _ in range(4):
        assert (await cl.post("/v1/phone/verify", json={"code": bad})).status_code == 400
    assert (await cl.post("/v1/phone/verify", json={"code": bad})).status_code == 429
    assert (await cl.post("/v1/phone/verify", json={"code": good})).status_code == 410


async def test_existing_number_switch(client):
    cl = client
    num = _phone()
    await _guest(cl)
    await cl.post("/v1/phone/start", json={"phone": num})
    assert (await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})).json()["status"] == "linked"

    await _guest(cl)  # baska cihaz / yeni misafir
    await cl.post("/v1/phone/start", json={"phone": num})
    r = await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})
    assert r.json()["status"] == "exists"
    assert (await _me(cl))["verified"] is False  # onaysiz hicbir sey degismez
    r = await cl.post("/v1/phone/switch")
    assert r.status_code == 200, r.text
    assert (await _me(cl))["verified"] is True
    # kanit bir kez kullanilir
    assert (await cl.post("/v1/phone/switch")).status_code in (401, 410)


async def test_switch_without_proof(client):
    cl = client
    await _guest(cl)
    assert (await cl.post("/v1/phone/switch")).status_code == 410


async def test_l2_works_after_verification(client):
    cl = client
    await _guest(cl)
    r = await cl.post("/v1/chat", json={"message": "tesisat ustası"})
    body = r.json()
    r = await cl.post("/v1/cards/answer", json={"card_id": body["card"]["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "a", "district": "Atakum", "radius": 5}}}})
    c2 = r.json()["card"]
    await cl.post("/v1/cards/answer", json={"card_id": c2["card_id"], "action": "confirm", "answers": {"ok": {"value": True}}})
    req = {"contacts": [{"name": "Y", "phone": "05321112233"}]}
    r = await cl.post(f"/v1/intents/{body['intent_id']}/providers", json=req)
    assert r.status_code == 403 and r.headers.get("X-N3-Need") == "phone"

    await cl.post("/v1/phone/start", json={"phone": _phone()})
    assert (await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})).json()["status"] == "linked"
    r = await cl.post(f"/v1/intents/{body['intent_id']}/providers", json=req)
    assert r.status_code == 200, r.text


async def _intent(cl, text="Evimi boyatmak istiyorum"):
    r = await cl.post("/v1/chat", json={"message": text})
    assert r.status_code == 200, r.text
    return r.json()["intent_id"]


async def _job_ids(cl):
    r = await cl.get("/v1/jobs")
    assert r.status_code == 200, r.text
    return {j["intent_id"] for j in r.json()["jobs"]}


async def test_switch_carries_guest_work(client):
    cl = client
    num = _phone()
    await _guest(cl)
    own = await _intent(cl, "Klimam soğutmuyor")
    own_salon = await _intent(cl, "Kuaför salonum için randevu vereceğim")
    await cl.post("/v1/phone/start", json={"phone": num})
    assert (await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})).json()["status"] == "linked"

    # baska cihaz: misafirken is acar, sonra ayni numarayla girer ve islerini tasir
    await _guest(cl)
    carried = await _intent(cl)
    salon = await _intent(cl, "Berber dükkanım için randevu vereceğim")  # isletme rolu: iki hesapta da var
    detail_before = (await cl.get(f"/v1/jobs/{carried}")).json()
    await cl.post("/v1/phone/start", json={"phone": num})
    assert (await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})).json()["status"] == "exists"
    r = await cl.post("/v1/phone/switch", json={"merge": True})
    assert r.status_code == 200, r.text
    assert r.json()["merged"]["merged"] is True and r.json()["merged"]["intents"] >= 1
    ids = await _job_ids(cl)
    assert {own, carried} <= ids
    assert (await cl.get(f"/v1/jobs/{salon}")).status_code == 200
    assert (await cl.get(f"/v1/jobs/{own_salon}")).status_code == 200
    # tasinan isin karti ve gecmisi ayni
    detail_after = (await cl.get(f"/v1/jobs/{carried}")).json()
    assert detail_after.get("title") == detail_before.get("title")
    # tasinan is hesabin kendi rol kenarina bagli; panel calisir
    me = await _me(cl)
    assert me["verified"] is True and len([r for r in me["roles"] if r.get("active")]) >= 1


async def test_switch_without_merge_leaves_guest_work(client):
    cl = client
    num = _phone()
    await _guest(cl)
    await cl.post("/v1/phone/start", json={"phone": num})
    await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})

    await _guest(cl)
    left = await _intent(cl)
    await cl.post("/v1/phone/start", json={"phone": num})
    await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})
    r = await cl.post("/v1/phone/switch", json={"merge": False})
    assert r.status_code == 200 and r.json()["merged"] is None
    assert left not in await _job_ids(cl)


class _RemoteSms:
    """Twilio Verify gibi: kodu saglayici uretir ve dogrular."""
    name = "fake_verify"
    remote_code = True

    def __init__(self):
        self.codes = {}

    async def send(self, to, text):
        ref = f"VE{len(self.codes)}"
        self.codes[ref] = "424242"
        return ref

    async def check(self, ref, code):
        if ref not in self.codes:
            return None
        if code == self.codes[ref]:
            del self.codes[ref]
            return True
        return False


async def test_remote_code_provider(client):
    from app.sms import set_sms_provider
    cl = client
    remote = _RemoteSms()
    set_sms_provider(remote)
    await _guest(cl)
    r = await cl.post("/v1/phone/start", json={"phone": _phone()})
    assert r.status_code == 200, r.text
    r = await cl.post("/v1/phone/verify", json={"code": "111111"})
    assert r.status_code == 400 and "deneme" in r.json()["detail"]
    r = await cl.post("/v1/phone/verify", json={"code": "424242"})
    assert r.status_code == 200 and r.json()["status"] == "linked", r.text
    assert (await _me(cl))["verified"] is True
    r = await cl.post("/v1/phone/verify", json={"code": "424242"})
    assert r.status_code == 410
