"""Yonetim › faturalar (133) uctan uca: finans yoneticisi kesilemeyen faturayi gorur, fatura bilgisini duzeltip
yeniden kestirir; panelde iptal edileni isaretler, yeni ETTN ile yeniden kestirir. Kendi odemesinin fatura bilgisini
degistiremez; yetkisiz kisi listeyi goremez, islem yapamaz."""
import psycopg
import pytest

from app import invoices
from app.invoices.fake import FakeInvoicer
from tests.test_admin_settings_db import _as, _person, restore  # noqa: F401  (fikstur)
from tests.test_credit_db import ADMIN, BILL, PH, client  # noqa: F401  (fikstur)
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_invoice_db import _now, _pay

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
COMPANY = {**BILL, "kind": "company", "name": "Örnek Ltd. Şti.", "tax_id": "1234567890", "tax_office": "Çankya"}


@pytest.fixture(autouse=True)
def _fresh_settings():
    from app.config import get_settings
    yield
    get_settings.cache_clear()


async def _buy(cl, billing):
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 10000, "billing": billing, "phone": PH, "accept_terms": True, "method": "card"})
    assert r.status_code == 200, r.text
    oid = r.json()["merchant_oid"]
    assert (await cl.post(f"/odeme/deneme/{oid}", data={"status": "success"}, follow_redirects=False)).status_code == 303
    return oid


async def test_finance_reissues_failed_and_cancelled_invoice(client, restore, monkeypatch):  # noqa: F811
    from app.config import get_settings
    from app.credit import worker
    cl = client
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.admin_invoices()')").fetchone()[0]:
            pytest.skip("133_admin_invoices.sql yuklu degil")
    monkeypatch.setenv("N3_INVOICE", "fake")
    get_settings.cache_clear()
    while sum((await worker.issue_invoices()).values()):      # onceki testlerden kalanlar
        pass
    boss, buyer = await _person(cl, "Finans Bir"), await _person(cl, "Alıcı")
    restore.append(boss[1])
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SELECT core.admin_grant(%s, '{finance}')", (boss[1],))

    async def ok(method, path, body=None):
        r = await cl.request(method, path, json=body)
        assert r.status_code == 200, r.text
        return r.json()

    # 1) vergi dairesi yanlis: entegrator kesin hata verir, fatura "kesilemedi"
    real_issue = FakeInvoicer.issue

    async def bad(self, req):
        if req.tax_office == "Çankya":
            return invoices.InvoiceResult(ok=False, error="vergi dairesi bulunamadi", final=True)
        return await real_issue(self, req)
    monkeypatch.setattr(FakeInvoicer, "issue", bad)
    _as(cl, buyer)
    oid = await _buy(cl, COMPANY)
    assert (await worker.issue_invoices())["failed"] == 1
    pid = str(_pay(oid)[0])
    assert (await cl.get("/v1/admin/settings")).status_code == 403          # yetkisiz: sayfa yok
    assert (await cl.post(f"/v1/admin/invoices/{pid}/requeue", json={"reason": "deneme"})).status_code == 403

    _as(cl, boss)
    inv = (await ok("GET", "/v1/admin/settings"))["invoices"]
    x = next(i for i in inv["open"] if i["oid"] == oid)
    assert x["status"] == "failed" and "vergi dairesi" in x["error"] and not x["queued"] and not x["mine"]
    assert x["billing"]["tax_office"] == "Çankya" and inv["counts"]["failed"] >= 1
    r = await cl.post(f"/v1/admin/invoices/{pid}/requeue", json={"reason": ""})
    assert r.status_code == 422                                              # gerekce zorunlu
    fixed = {**COMPANY, "tax_office": "Çankaya"}
    await ok("POST", f"/v1/admin/invoices/{pid}/requeue", {"reason": "vergi dairesi düzeltildi", "billing": fixed})
    r = await cl.post(f"/v1/admin/invoices/{pid}/requeue", json={"reason": "yine"})
    assert r.status_code == 409 and "sırada" in r.json()["detail"]
    assert next(i for i in (await ok("GET", "/v1/admin/settings"))["invoices"]["open"] if i["oid"] == oid)["queued"]
    _now(oid)
    assert (await worker.issue_invoices())["issued"] == 1
    p = _pay(oid)
    assert p[1] == "issued" and p[2].startswith("DNM")
    first_no, first_ettn = p[2], p[3]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        assert c.execute("SELECT billing ->> 'tax_office', billing ->> 'name' FROM core.payments WHERE id = %s",
                         (pid,)).fetchone() == ("Çankaya", COMPANY["name"])

    # 2) kesilmis fatura listede; PDF acilir; panelde iptal edildi isaretlenir
    rec = next(i for i in (await ok("GET", "/v1/admin/settings"))["invoices"]["recent"] if i["oid"] == oid)
    assert rec["status"] == "issued" and rec["invoice_no"] == first_no
    r = await cl.get(f"/v1/admin/invoices/{pid}/pdf", follow_redirects=False)
    assert r.status_code == 303 and str(first_ettn) in r.headers["location"]
    assert (await cl.post(f"/v1/admin/invoices/{pid}/requeue", json={"reason": "kesilmis"})).status_code == 404
    await ok("POST", f"/v1/admin/invoices/{pid}/cancelled", {"reason": "unvan hatalı, panelde iptal"})
    assert (await cl.post(f"/v1/admin/invoices/{pid}/cancelled", json={"reason": "iki kez"})).status_code == 404
    _as(cl, buyer)
    pay = next(x for x in (await ok("GET", "/v1/credit"))["payments"] if str(x["id"]) == pid)
    assert pay["invoice"] == "Fatura iptal edildi" and not pay["invoice_url"]
    assert (await cl.get(f"/v1/credit/payments/{oid}/fatura")).status_code == 409

    # 3) yeniden kes: yeni ETTN, yeni numara; eskisi denetim izinde
    _as(cl, boss)
    await ok("POST", f"/v1/admin/invoices/{pid}/requeue", {"reason": "doğru unvanla yeniden"})
    assert _pay(oid)[3] is None
    assert (await worker.issue_invoices())["issued"] == 1
    p = _pay(oid)
    assert p[1] == "issued" and p[3] is not None and p[3] != first_ettn and p[2] != first_no
    with psycopg.connect(ADMIN, autocommit=True) as c:
        log = c.execute("""SELECT action, payload FROM core.admin_log WHERE target_id = %s ORDER BY created_at""", (pid,)).fetchall()
    assert [a for a, _ in log] == ["invoice.requeue", "invoice.cancelled", "invoice.requeue"]
    assert log[0][1]["billing_fields"] == ["tax_office"] and log[2][1]["old_invoice_no"] == first_no
    assert "Çankaya" not in str(log)                                          # kisisel bilgi izine yazilmaz

    # 4) kendi odemesi: yeniden kesebilir ama fatura bilgisini degistiremez
    monkeypatch.setattr(FakeInvoicer, "issue", bad)
    oid2 = await _buy(cl, COMPANY)
    assert (await worker.issue_invoices())["failed"] == 1
    pid2 = str(_pay(oid2)[0])
    assert next(i for i in (await ok("GET", "/v1/admin/settings"))["invoices"]["open"] if i["oid"] == oid2)["mine"]
    r = await cl.post(f"/v1/admin/invoices/{pid2}/requeue", json={"reason": "kendim", "billing": {**COMPANY, "tax_office": "Çankaya"}})
    assert r.status_code == 403 and "Kendi ödemenin" in r.json()["detail"]
    await ok("POST", f"/v1/admin/invoices/{pid2}/requeue", {"reason": "entegratör düzeldi"})
    assert _pay(oid2)[1] == "pending"
