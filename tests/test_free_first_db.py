"""Ilk X yayin ucretsiz (090) uctan uca: finans onerir, baskasi onaylar; hak bitince ucret bugunku gibi istenir; sure
icinde yeniden yayin hak harcamaz; sayfa yayininda da ayni kural islere bakmadan calisir."""
import psycopg
import pytest

from app import legal
from tests.test_admin_settings_db import _as, _person, restore  # noqa: F401
from tests.test_credit_db import client  # noqa: F401
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_listing_fee_db import _price, _q, _sell, _verify, _vis
from tests.test_page_fees_db import _save, _start

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
PUB = {"on": True, "accept_terms": True}


@pytest.fixture(autouse=True)
def ready(restore):  # noqa: F811
    if not _q("SELECT to_regclass('core.fee_waivers')")[0][0]:
        pytest.skip("090_free_first.sql yuklu degil")
    return restore


def _copy(iid):
    """Ayni hesapta ayni asamada, henuz yayinlanmamis yeni bir is."""
    with psycopg.connect(ADMIN, autocommit=True) as c:
        return str(c.execute("""INSERT INTO core.intents (owner_id, role_edge_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
                                SELECT owner_id, role_edge_id, kind, 'draft', phase, goal_summary, constraints - 'listing_id', ttl_expires_at
                                  FROM core.intents WHERE id = %s RETURNING id""", (iid,)).fetchone()[0])


async def test_admin_sets_the_free_quota(client, ready):  # noqa: F811
    cl = client
    a, b = await _person(cl, "Finans Bir"), await _person(cl, "Finans Iki")
    ready += [a[1], b[1]]
    for x in (a, b):
        _q("SELECT core.admin_grant(%s, '{finance}')::text", x[1])
    _as(cl, a)
    rule = {"kind": "fixed", "amount_kurus": 3000, "free_first": 3}
    ps = {p["key"]: p for p in (await cl.get("/v1/admin/settings")).json()["prices"]}
    assert ps["listing_fee"]["free_quota"] and ps["page_publish"]["free_quota"] and not ps["sponsored_slot_day"]["free_quota"]
    r = await cl.post("/v1/admin/prices/sponsored_slot_day/propose", json={"rule": rule, "reason": "deneme"})
    assert r.status_code == 422
    for bad in (0, 1.5, "3", 1001):
        r = await cl.post("/v1/admin/prices/listing_fee/propose", json={"rule": {**rule, "free_first": bad}, "reason": "deneme"})
        assert r.status_code == 422, bad
    assert (await cl.post("/v1/admin/prices/listing_fee/propose", json={"rule": rule, "reason": "ilk ilanlar bizden"})).status_code == 200
    _as(cl, b)
    p = next(p for p in (await cl.get("/v1/admin/settings")).json()["prices"] if p["key"] == "listing_fee")
    assert p["pending"]["view"]["text"] == "30 TL, her hesaba ilk 3 ücretsiz"
    r = await cl.post("/v1/admin/prices/listing_fee/decide", json={"accept": True, "seen": p["pending"]["seen"]})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    legal._CACHE.update(at=0.0, val=None)      # sayfa kosullari bir dakika bellekte tutar; onceki deneme doldurmus olabilir
    assert "her hesaba ilk 3 ücretsiz" in (await cl.get("/fiyatlar")).text


async def test_first_listings_are_free_then_the_fee_comes_back(client):  # noqa: F811
    _price("active", {"kind": "fixed", "amount_kurus": 3000, "free_first": 2})
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    one, rows = await _sell(cl, {"state": "skipped"})
    assert "Ücretsiz hakkından" in rows["İlan ücreti"]
    f = (await _vis(cl, one))["fee"]
    assert f["state"] == "free" and f["free_left"] == 2 and "2 haktan 1. kullanım" in f["note"]
    r = await cl.post(f"/v1/jobs/{one}/visibility", json=PUB)
    assert r.status_code == 403 and r.headers["X-N3-Need"] == "phone"      # hak telefonu dogrulanmis hesabindir
    await _verify(cl)
    assert (await cl.post(f"/v1/jobs/{one}/visibility", json=PUB)).status_code == 200
    # sure icinde kaldirip yeniden yayinlamak hak harcamaz
    assert (await cl.post(f"/v1/jobs/{one}/visibility", json={"on": False})).status_code == 200
    f = (await _vis(cl, one))["fee"]
    assert f["state"] == "paid" and f["waived"]
    assert (await cl.post(f"/v1/jobs/{one}/visibility", json={"on": True})).status_code == 200

    two, three = _copy(one), _copy(one)
    f = (await _vis(cl, two))["fee"]
    assert f["free_left"] == 1 and "2 haktan 2. kullanım" in f["note"]
    assert (await cl.post(f"/v1/jobs/{two}/visibility", json=PUB)).status_code == 200
    f = (await _vis(cl, three))["fee"]
    assert f["state"] == "due" and f["amount_kurus"] == 3000
    r = await cl.post(f"/v1/jobs/{three}/visibility", json=PUB)
    assert r.status_code == 402 and not (await _vis(cl, three))["on"]
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    # hak kaldirilsa da ucretsiz yayinlanmis ilan suresi icinde yeniden ucret istemez
    _price("active", {"kind": "fixed", "amount_kurus": 3000})
    assert (await cl.post(f"/v1/jobs/{two}/visibility", json={"on": False})).status_code == 200
    assert (await _vis(cl, two))["fee"]["state"] == "paid"


async def test_page_publish_uses_the_same_rule(client):  # noqa: F811
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = 'active', attributes = attributes || %s::jsonb
                      WHERE owner_id IS NULL AND kind = 'price' AND name = 'page_publish'""",
                  ('{"version": 1, "rule": {"kind": "fixed", "amount_kurus": 7000, "free_first": 1}}',))
    cl = client
    iid = await _start(cl)
    await _verify(cl)
    r = await _save(cl, iid)
    assert r.status_code == 200, r.text
    assert _q("SELECT price_key, amount_kurus FROM core.fee_waivers WHERE intent_id = %s", iid) == [("page_publish", 7000)]
