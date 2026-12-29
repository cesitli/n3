"""Fatura isleri uctan uca (055 + 058 + 059 yuklu PostgreSQL). Ortam: tests/test_credit_db.py ile ayni.

Kapaliyken is bekler; acilinca kesilir, Kredim'de no ve "Faturayi ac" gorunur. Yanitsiz kalan gonderim yeniden
denenince once ayni ETTN sorulur (cift fatura yok). Bilgi hatasi: odeme "fatura bekliyor", finans yeniden kuyruga
alir. Baskasinin faturasi acilmaz.
"""
import psycopg
import pytest

from app import invoices
from app.invoices.fake import FakeInvoicer
from tests.test_credit_db import ADMIN, BILL, PH, _verified, client  # noqa: F401  (ayni fikstur)
from tests.test_flow_db import client as _client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture(autouse=True)
def _fresh_settings():
    from app.config import get_settings
    yield
    get_settings.cache_clear()                          # N3_INVOICE sonraki testlere tasinmasin


async def _paid(cl, amount=25000, billing=BILL):
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": amount, "billing": billing, "phone": PH, "accept_terms": True, "method": "card"})
    assert r.status_code == 200, r.text
    oid = r.json()["merchant_oid"]
    r = await cl.post(f"/odeme/deneme/{oid}", data={"status": "success"}, follow_redirects=False)
    assert r.status_code == 303
    return oid


def _pay(oid):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        return c.execute("""SELECT p.id, p.invoice_status, p.invoice_no, p.invoice_uuid, p.invoice_system,
                                   (SELECT j.status FROM core.jobs j WHERE j.job_type = 'invoice_issue'
                                     AND j.payload ->> 'payment_id' = p.id::text ORDER BY j.created_at DESC LIMIT 1) AS job
                              FROM core.payments p WHERE p.merchant_oid = %s""", (oid,)).fetchone()


def _now(oid):
    with psycopg.connect(ADMIN, autocommit=True) as c:      # yeniden deneme beklemesini atla
        c.execute("""UPDATE core.jobs SET run_at = now() WHERE job_type = 'invoice_issue' AND status = 'pending'
                       AND payload ->> 'payment_id' = (SELECT id::text FROM core.payments WHERE merchant_oid = %s)""", (oid,))


async def test_invoice_flow(client, monkeypatch):
    from app.config import get_settings
    from app.credit import worker
    cl = client
    await _verified(cl)
    monkeypatch.setenv("N3_INVOICE", "fake")
    get_settings.cache_clear()
    while sum((await worker.issue_invoices()).values()):      # onceki testlerden kalanlar: isci turda 20 fatura alir
        pass
    oid = await _paid(cl)

    # kapali: is bekler, ETTN bile atanmaz
    monkeypatch.setenv("N3_INVOICE", "off")
    get_settings.cache_clear()
    assert (await worker.issue_invoices()) == {"issued": 0, "retry": 0, "failed": 0}
    p = _pay(oid)
    assert p[1] == "pending" and p[3] is None and p[5] == "pending"
    v = (await cl.get("/v1/credit")).json()
    assert v["payments"][0]["invoice"] == "Fatura hazırlanıyor" and v["payments"][0]["invoice_url"] is None
    assert (await cl.get(f"/v1/credit/payments/{oid}/fatura")).status_code == 409

    # acildi: kesilir
    monkeypatch.setenv("N3_INVOICE", "fake")
    get_settings.cache_clear()
    out = await worker.issue_invoices()
    assert out["issued"] >= 1
    p = _pay(oid)
    assert p[1] == "issued" and p[2].startswith("DNM") and p[3] is not None and p[4] == "EARSIV" and p[5] == "done"
    v = (await cl.get("/v1/credit")).json()
    pay = next(x for x in v["payments"] if x["invoice_no"] == p[2])
    assert pay["invoice"] == "Fatura kesildi" and pay["invoice_url"] == f"/v1/credit/payments/{oid}/fatura"
    r = await cl.get(f"/v1/credit/payments/{oid}/fatura", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"https://deneme.invalid/fatura/{p[3]}.pdf"
    # ikinci tur bir sey yapmaz
    assert (await worker.issue_invoices())["issued"] == 0

    # baskasi bu faturayi acamaz
    cookies = dict(cl.cookies)
    await _verified(cl)
    assert (await cl.get(f"/v1/credit/payments/{oid}/fatura")).status_code == 404
    cl.cookies.clear()
    cl.cookies.update(cookies)


async def test_invoice_lost_reply_and_data_error(client, monkeypatch):
    from app.config import get_settings
    from app.credit import worker
    cl = client
    monkeypatch.setenv("N3_INVOICE", "fake")
    get_settings.cache_clear()
    await worker.issue_invoices()                       # onceki testlerden kalanlar
    await _verified(cl)

    # 1) fatura entegratorde kesildi ama yanit gelmedi: yeniden denemede ayni ETTN sorulur, ikinci fatura kesilmez
    real_issue = FakeInvoicer.issue
    sent = []

    async def lost(self, req):
        sent.append(req.ettn)
        await real_issue(self, req)
        return invoices.InvoiceResult(ok=False, error="zaman asimi")
    monkeypatch.setattr(FakeInvoicer, "issue", lost)
    oid = await _paid(cl, 10000)
    assert (await worker.issue_invoices())["retry"] == 1
    p = _pay(oid)
    assert p[1] == "pending" and p[5] == "pending" and sent == [p[3]]
    _now(oid)
    out = await worker.issue_invoices()
    assert out["issued"] == 1 and len(sent) == 1        # yeniden gonderilmedi, bulundu
    p2 = _pay(oid)
    assert p2[1] == "issued" and p2[3] == p[3] and p2[2].startswith("DNM")

    # 2) kurumsal alicida bilgi hatasi: kesin hata -> "fatura bekliyor"; finans duzeltir ve yeniden kuyruga alir
    monkeypatch.setattr(FakeInvoicer, "issue", real_issue)

    async def bad(self, req):
        return invoices.InvoiceResult(ok=False, error="vergi dairesi bulunamadi", final=True)
    monkeypatch.setattr(FakeInvoicer, "issue", bad)
    company = {**BILL, "kind": "company", "name": "Örnek Ltd. Şti.", "tax_id": "1234567801", "tax_office": "Çankaya"}
    oid = await _paid(cl, 10000, company)
    assert (await worker.issue_invoices())["failed"] == 1
    p = _pay(oid)
    assert p[1] == "failed" and p[3] is not None and p[5] == "failed"
    v = (await cl.get("/v1/credit")).json()
    assert next(x for x in v["payments"] if x["invoice"] == "Fatura bekliyor")
    monkeypatch.setattr(FakeInvoicer, "issue", real_issue)
    from app.db.pool import payments_tx
    async with payments_tx() as conn:
        ok = (await (await conn.execute("SELECT core.payments_invoice_requeue(%s) AS ok", (p[0],))).fetchone())["ok"]
        again = (await (await conn.execute("SELECT core.payments_invoice_requeue(%s) AS ok", (p[0],))).fetchone())["ok"]
    assert ok is True and again is False                 # ikinci kez is acilmaz
    assert (await worker.issue_invoices())["issued"] == 1
    p2 = _pay(oid)
    assert p2[1] == "issued" and p2[3] == p[3] and p2[4] == "EFATURA"   # ayni ETTN
    async with payments_tx() as conn:                    # kesilmis faturaya yeniden is acilmaz
        assert (await (await conn.execute("SELECT core.payments_invoice_requeue(%s) AS ok", (p[0],))).fetchone())["ok"] is False
    full = await worker.run_once()
    assert full["audit_issues"] == 0
