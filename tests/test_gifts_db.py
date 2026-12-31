"""Musteri kaydi ve hediye izni uctan uca (139): ilce ve telefon entegratore gider, telefon fatura kesilince bizden silinir;
hediye izni yalniz ayrica verilirse, sifreli saklanir, finans yoneticisi gorur, kisi geri alinca silinir."""
import psycopg
import pytest

from app.invoices.fake import FakeInvoicer
from tests.test_admin_settings_db import _as, _person, restore  # noqa: F401  (fikstur)
from tests.test_credit_db import ADMIN, BILL, PH, client  # noqa: F401  (fikstur)
from tests.test_flow_db import client as _client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
FULL = {**BILL, "district": "İlkadım"}


@pytest.fixture(autouse=True)
def _fresh_settings():
    from app.config import get_settings
    yield
    get_settings.cache_clear()


def _sql(q, *a):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        return c.execute(q, a).fetchone()


def _bill(oid):
    return _sql("SELECT billing FROM core.payments WHERE merchant_oid = %s", oid)[0]


async def _start(cl, method="card", **more):
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 10000, "billing": FULL, "phone": PH, "accept_terms": True,
                                                **({"method": method} if method else {}), **more})
    assert r.status_code == 200, r.text
    return r.json().get("merchant_oid")


async def _finish(cl, oid, status="success"):
    assert (await cl.post(f"/odeme/deneme/{oid}", data={"status": status}, follow_redirects=False)).status_code == 303


async def test_phone_reaches_integrator_then_leaves_our_record(client, restore, monkeypatch):  # noqa: F811
    from app.config import get_settings
    from app.credit import worker
    cl = client
    monkeypatch.setenv("N3_INVOICE", "fake")
    get_settings.cache_clear()
    while sum((await worker.issue_invoices()).values()):
        pass
    sent, real = [], FakeInvoicer.issue

    async def spy(self, req):
        sent.append(req)
        return await real(self, req)
    monkeypatch.setattr(FakeInvoicer, "issue", spy)
    await _person(cl, "Alıcı")
    oid = await _start(cl)
    assert _bill(oid)["phone"].startswith("+905") and _bill(oid)["district"] == "İlkadım"
    await _finish(cl, oid)
    assert "phone" in _bill(oid)                                 # fatura kesilene kadar durur
    assert (await worker.issue_invoices())["issued"] == 1
    assert sent[0].phone.startswith("+905") and sent[0].district == "İlkadım"
    assert "phone" not in _bill(oid) and _bill(oid)["district"] == "İlkadım"

    oid = await _start(cl)                                       # tutmayan odeme: numara durmaz
    await _finish(cl, oid, "failed")
    assert "phone" not in _bill(oid)


async def test_gift_consent_is_separate_sealed_and_revocable(client, restore):  # noqa: F811
    cl = client
    boss, buyer = await _person(cl, "Finans Bir"), await _person(cl, "Alıcı")
    restore.append(boss[1])
    _sql("SELECT core.admin_grant(%s, '{finance}')", boss[1])

    async def listed():
        _as(cl, boss)
        r = await cl.get("/v1/admin/gifts")
        assert r.status_code == 200, r.text
        _as(cl, buyer)
        return r.json()["items"]

    _as(cl, buyer)
    assert (await cl.get("/v1/admin/gifts")).status_code == 403
    before = await listed()
    await _finish(cl, await _start(cl))                          # izin verilmeden odeme: hicbir sey saklanmaz
    assert (await cl.get("/v1/credit/gift")).json() == {"open": True, "given": None}
    await _start(cl, method=None, gift_ok=True)                  # yalniz ozet: izin yazilmaz
    assert (await cl.get("/v1/credit/gift")).json()["given"] is None

    await _start(cl, gift_ok=True)
    assert (await cl.get("/v1/credit")).json()["gift"]["given"]
    raw = bytes(_sql("SELECT contact FROM core.gift_consents WHERE owner_id = %s", buyer[1])[0])
    assert "Deneme".encode() not in raw                          # acik metin yok
    items = await listed()
    assert len(items) == len(before) + 1
    assert items[0]["name"] == BILL["name"] and items[0]["district"] == "İlkadım" and items[0]["phone"].startswith("+905")
    assert _sql("SELECT count(*) FROM core.admin_log WHERE action = 'gift.list' AND admin_id = %s", boss[1])[0] >= 2

    assert (await cl.request("DELETE", "/v1/credit/gift")).status_code == 200
    assert (await cl.get("/v1/credit/gift")).json()["given"] is None
    assert _sql("SELECT contact IS NULL AND withdrawn_at IS NOT NULL FROM core.gift_consents WHERE owner_id = %s", buyer[1])[0]
    assert len(await listed()) == len(before)


async def test_payment_works_before_the_migration_is_run(client, monkeypatch):  # noqa: F811
    """Kod yuklendi ama 139 henuz calistirilmadi: odeme eskisi gibi yurur, yeni alanlar yazilmaz."""
    from app.credit import gifts

    async def no(conn):
        return False
    monkeypatch.setattr(gifts, "installed", no)
    await _person(client, "Alıcı")
    b = _bill(await _start(client))
    assert "phone" not in b and "district" not in b and b["city"] == BILL["city"]
    assert (await client.get("/v1/credit/gift")).json() == {"open": False, "given": None}
