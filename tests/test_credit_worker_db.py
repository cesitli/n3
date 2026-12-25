"""Odeme iscisi uctan uca (055 + 058 yuklu PostgreSQL). Ortam: tests/test_credit_db.py ile ayni.

Karta iade: basarili (kurulus iade etti), kesin hata (kredi ayni partiye geri yazilir), belirsiz (istek gitti,
sonuc bilinmiyor: hicbir sey yazilmaz, denetim gosterir, finans elle kapatir). Mutabakat: bildirimi gelmeyen
odeme kurulusa sorulur ve bir kez yazilir. Zamanlanmis gorevler ve denetim calisir.
"""
import psycopg
import pytest

from app.payments import CallbackResult, RefundResult
from app.payments.fake import FakeAdapter
from tests.test_credit_db import ADMIN, BILL, PH, _verified, client  # noqa: F401  (ayni fikstur)
from tests.test_flow_db import client as _client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


async def _paid_lot(cl, amount=25000):
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": amount, "billing": BILL, "phone": PH, "accept_terms": True, "method": "card"})
    assert r.status_code == 200, r.text
    oid = r.json()["merchant_oid"]
    r = await cl.post(f"/odeme/deneme/{oid}", data={"status": "success"}, follow_redirects=False)
    assert r.status_code == 303
    v = (await cl.get("/v1/credit")).json()
    lot = next(x for x in v["lots"] if x["refundable"])
    return oid, lot["id"]


def _job(op_id):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        row = c.execute("SELECT status, attempts, last_error FROM core.jobs WHERE job_type = 'psp_refund'"
                        " AND payload ->> 'op_id' = %s", (str(op_id),)).fetchone()
    return row


async def test_worker_refunds(client, monkeypatch):
    from app.credit import worker
    cl = client
    await worker.refunds()                     # onceki testlerden kalan isler (deneme kurulusu: basarili)
    await _verified(cl)

    # 1) basarili iade: kredi zaten dusulmustu; sonuc yazilir, is kapanir, denetim temiz
    _, lot = await _paid_lot(cl)
    op = (await cl.post(f"/v1/credit/lots/{lot}/refund")).json()["op_id"]
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    out = await worker.refunds()
    assert out["done"] >= 1 and out["uncertain"] == 0
    assert _job(op)[0] == "done"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    assert all(str(r["ref"]) != op for r in await worker.audit())

    # 2) kesin hata: kredi ayni partiye geri yazilir
    async def refused(self, merchant_oid, psp_ref, amount_kurus, reference):
        return RefundResult(ok=False, error="kurulus reddetti", final=True)
    monkeypatch.setattr(FakeAdapter, "refund", refused)
    _, lot = await _paid_lot(cl)
    op = (await cl.post(f"/v1/credit/lots/{lot}/refund")).json()["op_id"]
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    out = await worker.refunds()
    assert out["failed"] == 1
    assert _job(op)[0] == "failed"
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 25000
    assert all(str(r["ref"]) != op for r in await worker.audit())

    # 3) gecici hata: yeniden denenir (geri cekilerek); kredi beklemede kalir
    async def busy(self, merchant_oid, psp_ref, amount_kurus, reference):
        return RefundResult(ok=False, error="kurulus mesgul", final=False)
    monkeypatch.setattr(FakeAdapter, "refund", busy)
    op = (await cl.post(f"/v1/credit/lots/{lot}/refund")).json()["op_id"]
    out = await worker.refunds()
    assert out["retry"] == 1
    st, attempts, err = _job(op)
    assert st == "pending" and attempts == 1 and err == "kurulus mesgul"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0

    # 4) belirsiz (istek gitti, yanit yok): yinelenmez, kredi geri yazilmaz; denetim gosterir
    async def lost(self, merchant_oid, psp_ref, amount_kurus, reference):
        return RefundResult(ok=False, error="zaman asimi", final=False, uncertain=True)
    monkeypatch.setattr(FakeAdapter, "refund", lost)
    with psycopg.connect(ADMIN, autocommit=True) as c:      # bekleme suresini atla
        c.execute("UPDATE core.jobs SET run_at = now() WHERE payload ->> 'op_id' = %s", (op,))
    out = await worker.refunds()
    assert out["uncertain"] == 1
    assert _job(op)[0] == "failed"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    stuck = [r for r in await worker.audit() if str(r["ref"]) == op]
    assert len(stuck) == 1 and stuck[0]["check_name"] == "card_refund_open"
    # finans kurulus panelinde iadeyi gordu: odeme rolu sonucu yazar; denetim temizlenir, ikinci yazim bir sey yapmaz
    from app.db.pool import payments_tx
    async with payments_tx() as conn:
        await conn.execute("SELECT core.card_refund_settle(%s, true, 'elle-1')", (op,))
        await conn.execute("SELECT core.card_refund_settle(%s, false, NULL)", (op,))
    assert all(str(r["ref"]) != op for r in await worker.audit())
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0


async def test_worker_reconcile_and_timers(client, monkeypatch):
    from app.credit import worker
    cl = client
    await _verified(cl)
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 10000, "billing": BILL, "phone": PH, "accept_terms": True, "method": "card"})
    oid = r.json()["merchant_oid"]
    # bildirim hic gelmedi; odeme 10 dakika once acilmis
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.payments SET created_at = now() - interval '10 minutes' WHERE merchant_oid = %s", (oid,))

    async def still_open(self, merchant_oid):
        return None
    monkeypatch.setattr(FakeAdapter, "query", still_open)
    out = await worker.reconcile()
    assert out["settled"] == 0 and out["open"] >= 1
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "created"

    async def paid(self, merchant_oid):
        if merchant_oid != oid:
            return None
        return CallbackResult(merchant_oid=oid, ok=True, paid_kurus=10000, psp_ref=f"fake-{oid}", failure=None,
                              test_mode=True)
    monkeypatch.setattr(FakeAdapter, "query", paid)
    out = await worker.reconcile()
    assert out["settled"] == 1
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "succeeded"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 10000
    # gec gelen asil bildirim: ikinci kez yazilmaz
    form = FakeAdapter("f" * 48, "https://test").signed_form(oid, "success", 10000)
    assert (await cl.post("/v1/payments/callback/fake", data=form)).text == "OK"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 10000
    out = await worker.reconcile()
    assert out["settled"] == 0

    t = await worker.timers()
    assert set(t) == {"holds_released", "lots_expired", "payments_expired"}
    full = await worker.run_once()
    assert full["audit_issues"] == 0
