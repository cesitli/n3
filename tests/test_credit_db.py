"""Hizmet kredisi uctan uca (055 yuklu PostgreSQL). Ortam: tests/test_flow_db.py ile ayni.

Yukleme -> deneme odeme kurulusu -> imzali bildirim (n3_pay rolu) -> kredi; tekrar gelen bildirim; bozuk imza;
kalici onay; karta iade; baskasinin odemesi gorunmez. Fiyat ve politika burada n3_admin ile dogrudan acilir
(uygulamada iki finans yoneticisi acar; o kural 055_credit_test.sql'de sinanir).
"""
import json
import re
import secrets

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests.test_flow_db import ADMIN, PW, client as _client  # noqa: F401  (ayni fikstur)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
SECRET = "f" * 48


def _open_prices():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = 'active', attributes = attributes || '{"version": 1}'
                      WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default'""")
        c.execute("""UPDATE core.nodes SET status = 'active',
                            attributes = attributes || jsonb_build_object('version', greatest(coalesce((attributes ->> 'version')::int, 0), 1),
                                                                          'rule', coalesce(attributes -> 'rule', '{"kind":"fixed","amount_kurus":3000}'))
                      WHERE owner_id IS NULL AND kind = 'price' AND name IN ('promo_result', 'listing_fee')""")
        c.execute("RESET ROLE")
        c.execute("""DO $$ BEGIN
                       IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='n3_pay') THEN
                         CREATE ROLE n3_pay LOGIN IN ROLE n3_payments; END IF; END $$""")
        c.execute(psycopg.sql.SQL("ALTER ROLE n3_pay PASSWORD {}").format(psycopg.sql.Literal(PW)))
    p = conninfo_to_dict(ADMIN)
    host = p.get("host") or "127.0.0.1"
    host = "127.0.0.1" if host.startswith("/") else host
    return make_conninfo(host=host, port=p.get("port") or "5432", dbname=p["dbname"], user="n3_pay", password=PW)


@pytest.fixture
async def client(monkeypatch, _client):  # noqa: F811
    from app.config import get_settings
    from app.db import pool
    from app.sms import set_sms_provider
    from app.sms.console import ConsoleSms
    monkeypatch.setenv("N3_PAYMENTS_DATABASE_URL", _open_prices())
    monkeypatch.setenv("N3_PSP", "fake")
    monkeypatch.setenv("N3_PSP_FAKE_SECRET", SECRET)
    monkeypatch.setenv("N3_SMS_PROVIDER", "console")
    monkeypatch.setenv("N3_DEV_ALLOW_UNVERIFIED_L2", "false")
    get_settings.cache_clear()
    sms = ConsoleSms()
    set_sms_provider(sms)
    _client.sms = sms
    yield _client
    with psycopg.connect(ADMIN, autocommit=True) as c:   # acik ilan ucreti baska testlerin ilanini ucretli yapmasin
        c.execute("SET ROLE n3_admin")
        c.execute("UPDATE core.nodes SET status = 'proposed' WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee'")
    set_sms_provider(None)
    if pool._pay_pool is not None:
        await pool._pay_pool.close()
        pool._pay_pool = None


async def _verified(cl):
    cl.cookies.clear()
    r = await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    assert r.status_code == 200, r.text
    num = "05" + "".join(str(secrets.randbelow(10)) for _ in range(9))
    assert (await cl.post("/v1/phone/start", json={"phone": num})).status_code == 200
    code = re.search(r"kodunuz: (\d{6})", cl.sms.sent[-1][1]).group(1)
    r = await cl.post("/v1/phone/verify", json={"code": code})
    assert r.status_code == 200, r.text


BILL = {"kind": "person", "name": "Deneme Kişi", "email": "deneme@ornek.com", "address": "Deneme Sk. No 1", "city": "Samsun"}
PH = "0532 000 00 00"


async def test_topup_flow(client):
    cl = client
    cl.cookies.clear()
    r = await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    assert r.status_code == 200
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 0 and v["topup_open"] is True and v["packages"]
    # misafir yukleyemez: telefon dogrulamasi istenir
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 25000, "billing": BILL, "phone": PH, "accept_terms": True})
    assert r.status_code == 403 and r.headers.get("X-N3-Need") == "phone"

    await _verified(cl)
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 12345, "billing": BILL, "phone": PH, "accept_terms": True})
    assert r.status_code == 400                        # yalniz paketler
    # ozet: odeme baslamaz, acik odeme sekilleri gelir
    ask = {"amount_kurus": 25000, "billing": BILL, "phone": PH, "accept_terms": True}
    r = await cl.post("/v1/credit/topup", json=ask)
    assert r.json()["checkout"] is None and [(m["id"], m["ready"]) for m in r.json()["methods"]] == [("card", True), ("eft", True)]
    assert (await cl.get("/v1/credit")).json()["payments"] == []
    assert (await cl.post("/v1/credit/topup", json={**ask, "method": "kripto"})).status_code == 409
    r = await cl.post("/v1/credit/topup", json={**ask, "method": "card"})
    assert r.status_code == 200, r.text
    oid = r.json()["merchant_oid"]
    assert r.json()["checkout"] == {"kind": "embed", "url": f"https://test/odeme/deneme/{oid}"}
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "created"
    # odeme sayfasindan donmek kredi yazmaz
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0

    from app.payments.fake import FakeAdapter
    form = FakeAdapter(SECRET, "https://test").signed_form(oid, "success", 25000)
    r = await cl.post("/v1/payments/callback/fake", data={**form, "hash": "0" * 64})
    assert r.status_code == 400                        # bozuk imza: hicbir sey yazilmaz
    r = await cl.post("/v1/payments/callback/paytr", data=form)
    assert r.status_code == 404                        # anahtari girilmemis kurulus
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "created"

    r = await cl.post(f"/odeme/deneme/{oid}", data={"status": "success"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/odeme-sonuc/{oid}"
    r = await cl.post("/v1/payments/callback/fake", data=form)       # ayni bildirim tekrar: yazmaz, yine OK
    assert r.status_code == 200 and r.text == "OK"
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 25000 and v["available"] == "250 TL"
    assert len(v["lots"]) == 1 and v["lots"][0]["refundable"] and v["lots"][0]["invoice"] == "Fatura hazırlanıyor"
    assert v["payments"][0]["status"] == "succeeded"
    assert [s["kind"] for s in v["statement"]] == ["topup"]

    # kalici onay: guncel kural surumuyla; eski surum reddedilir
    pr = next(p for p in v["prices"] if p["key"] == "promo_result")
    assert pr["mandate"] is True
    assert next(p for p in v["prices"] if p["key"] == "listing_fee")["mandate"] is False
    r = await cl.post("/v1/credit/mandates", json={"price_key": "promo_result", "version": pr["version"] + 1,
                                                   "monthly_budget_kurus": 25000})
    assert r.status_code == 409
    r = await cl.post("/v1/credit/mandates", json={"price_key": "listing_fee", "version": 1, "monthly_budget_kurus": 25000})
    assert r.status_code == 400
    r = await cl.post("/v1/credit/mandates", json={"price_key": "promo_result", "version": pr["version"],
                                                   "monthly_budget_kurus": 25000, "valid_days": 90})
    assert r.status_code == 200, r.text
    m = (await cl.get("/v1/credit")).json()["mandates"]
    assert len(m) == 1 and m[0]["budget"] == "250 TL" and m[0]["used"] == "0 TL" and m[0]["until"]
    assert (await cl.delete("/v1/credit/mandates/promo_result")).status_code == 200
    assert (await cl.delete("/v1/credit/mandates/promo_result")).status_code == 404

    # baskasi bu odemeyi goremez
    cookies = dict(cl.cookies)
    await _verified(cl)
    assert (await cl.get(f"/v1/credit/payments/{oid}")).status_code == 404
    assert (await cl.post(f"/odeme/deneme/{oid}", data={"status": "success"})).status_code == 404
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    cl.cookies.clear()
    cl.cookies.update(cookies)

    # karta iade: kalan kredi iade edilir, ikinci istek bir sey yazmaz
    lot = v["lots"][0]["id"]
    r = await cl.post(f"/v1/credit/lots/{lot}/refund")
    assert r.status_code == 200, r.text
    assert (await cl.post(f"/v1/credit/lots/{lot}/refund")).status_code == 402
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 0 and v["statement"][0]["kind"] == "card_refund"
    assert v["payments"][0]["refunded"] == "250 TL"


async def test_failed_payment_writes_nothing(client):
    cl = client
    await _verified(cl)
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 10000, "billing": BILL, "phone": PH, "accept_terms": True, "method": "eft"})
    oid = r.json()["merchant_oid"]
    r = await cl.post(f"/odeme/deneme/{oid}", data={"status": "failed"}, follow_redirects=False)
    assert r.status_code == 303
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "failed"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    # panelde kredi baglantisi gorunur
    me = (await cl.get("/v1/me")).json()
    assert any(b["id"] == "credit" for b in me["screen"]["blocks"])


async def test_steps_without_payment_provider(client, monkeypatch):
    """Odeme kurulusu bagli degilken adimlar sonuna kadar yurunur; siparis, kredi ya da fatura bilgisi yazilmaz."""
    from app.config import get_settings
    monkeypatch.setenv("N3_PSP", "off")
    get_settings.cache_clear()
    cl = client
    cl.cookies.clear()
    await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    v = (await cl.get("/v1/credit")).json()
    assert v["topup_open"] is True and v["payment_ready"] is False
    ask = {"amount_kurus": 25000, "billing": BILL, "phone": PH, "accept_terms": True}
    r = await cl.post("/v1/credit/topup", json=ask)              # denetimler gercekle ayni: once giris
    assert r.status_code == 403 and r.headers.get("X-N3-Need") == "phone"

    await _verified(cl)
    assert (await cl.post("/v1/credit/topup", json={**ask, "amount_kurus": 12345})).status_code == 400
    assert (await cl.post("/v1/credit/topup", json={**ask, "accept_terms": False})).status_code == 422
    r = await cl.post("/v1/credit/topup", json=ask)
    assert r.status_code == 200, r.text
    x = r.json()
    assert x["checkout"] is None and x["summary"] == {"total": "250 TL", "net": "208,33 TL", "vat": "41,67 TL"}
    assert [(m["id"], m["ready"]) for m in x["methods"]] == [("card", False), ("eft", False)] and "message" not in x
    r = await cl.post("/v1/credit/topup", json={**ask, "method": "card"})      # "Öde": yalniz acik mesaj
    assert r.status_code == 200 and r.json()["checkout"] is None and "onay sürecinde" in r.json()["message"]
    v = (await cl.get("/v1/credit")).json()
    assert v["payments"] == [] and v["available_kurus"] == 0 and v["statement"] == []
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT count(*) FROM core.payments WHERE psp = 'onizleme'").fetchone()[0] == 0


async def test_approved_settings_open_methods(client, monkeypatch):
    """Yonetim ekraninda onaylanan ayar (073) odeme adimini belirler; .env'deki N3_PSP=off onu kapatmaz."""
    from app.config import get_settings
    rules = {"primary": "paytr", "backup": None, "providers": {
        "paytr": {"enabled": True, "test_mode": False, "methods": ["card", "eft"]}}}
    row = "owner_id IS NULL AND kind = 'payment_policy' AND name = 'default'"

    def put(status, attrs):
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            c.execute(f"UPDATE core.nodes SET status = %s, attributes = %s::jsonb WHERE {row}", (status, json.dumps(attrs)))

    with psycopg.connect(ADMIN) as c:
        prev = c.execute(f"SELECT status, attributes FROM core.nodes WHERE {row}").fetchone()
    if prev is None:
        pytest.skip("073_payment_settings.sql yuklu degil")
    monkeypatch.setenv("N3_PSP", "off")
    for k in ("ID", "KEY", "SALT"):
        monkeypatch.setenv("N3_PAYTR_MERCHANT_" + k, "deneme")
    get_settings.cache_clear()
    cl = client
    await _verified(cl)
    ask = {"amount_kurus": 25000, "billing": BILL, "phone": PH, "accept_terms": True}

    async def methods():
        return {m["id"]: m["ready"] for m in (await cl.post("/v1/credit/topup", json=ask)).json()["methods"]}
    try:
        put("active", {**prev[1], "rules": rules})
        assert await methods() == {"card": True, "eft": True}
        assert (await cl.get("/v1/credit")).json()["payment_ready"] is True
        rules["providers"]["paytr"] |= {"test_mode": True, "methods": ["card"]}      # test modu: musteriye acilmaz
        put("active", {**prev[1], "rules": rules})
        assert await methods() == {"card": False}
        rules["providers"]["paytr"]["enabled"] = False                                # ekrandan kapatildi
        put("active", {**prev[1], "rules": rules})
        assert await methods() == {}
        assert (await cl.post("/v1/credit/topup", json={**ask, "method": "card"})).status_code == 409
        # bildirim baglantisi (n3_payments) ayni ayari okur: canli moddaki kurulusun test bildirimi reddedilir
        from app import credit
        from app.payments import CallbackResult
        rules["providers"]["paytr"] |= {"enabled": True, "test_mode": False}
        put("active", {**prev[1], "rules": rules})
        cb = CallbackResult(merchant_oid="N3YOKYOKYOK", ok=True, paid_kurus=1, psp_ref="x", test_mode=True)
        assert await credit.settle("paytr", cb) == "test_ignored:not_found"     # kredi yok, kurulusa OK
        rules["providers"]["paytr"]["test_mode"] = True
        put("active", {**prev[1], "rules": rules})
        assert await credit.settle("paytr", cb) == "not_found"
    finally:
        put(*prev)


async def test_test_payment_in_live_mode_closes_without_credit(client, monkeypatch):
    """Kurulusun test odemesi canli ayarda: imzasi gecerliyse OK donulur (kurulus yeniden denemez, PayTR canli moda
    gecisi bunu bekler), siparis basarisiz kapanir, kredi ve fatura olusmaz. Imzasi tutmayan yine reddedilir."""
    import base64
    import hashlib
    import hmac
    from app.config import get_settings
    key, salt = "AbCdEfGhIjKlMnOp", "QrStUvWxYz012345"
    monkeypatch.setenv("N3_PAYTR_MERCHANT_ID", "123456")
    monkeypatch.setenv("N3_PAYTR_MERCHANT_KEY", key)
    monkeypatch.setenv("N3_PAYTR_MERCHANT_SALT", salt)
    monkeypatch.setenv("N3_PSP_TEST_MODE", "false")
    get_settings.cache_clear()
    cl = client
    await _verified(cl)
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 10000, "billing": BILL, "phone": PH, "accept_terms": True,
                                                "method": "card"})
    assert r.status_code == 200, r.text
    oid = r.json()["merchant_oid"]

    def form(status, total="10000", test="1"):
        h = base64.b64encode(hmac.new(key.encode(), (oid + salt + status + total).encode(), hashlib.sha256).digest()).decode()
        return {"merchant_oid": oid, "status": status, "total_amount": total, "hash": h, "test_mode": test,
                "payment_type": "card", "currency": "TL", "payment_amount": total}
    bad = {**form("success"), "hash": "x" * 44}
    r = await cl.post("/v1/payments/callback/paytr", data=bad)
    assert r.status_code == 400                                    # imza tutmuyor: reddedilir, yazilmaz
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "created"
    for _ in range(2):                                             # kurulusun tekrari da OK alir
        r = await cl.post("/v1/payments/callback/paytr", data=form("success"))
        assert r.status_code == 200 and r.text == "OK"
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "failed"
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 0 and v["lots"] == [] and v["statement"] == []
    with psycopg.connect(ADMIN) as c:
        row = c.execute("""SELECT p.failure, p.invoice_status,
                                  (SELECT count(*) FROM core.jobs j WHERE j.job_type = 'invoice_issue'
                                    AND j.payload ->> 'payment_id' = p.id::text)
                             FROM core.payments p WHERE p.merchant_oid = %s""", (oid,)).fetchone()
    assert row[0].startswith("test odemesi") and row[1] == "none" and row[2] == 0
    # ayni siparise sonradan "canli" bildirim gelse de (olmamali) kredi yazilmaz: siparis kapandi
    r = await cl.post("/v1/payments/callback/paytr", data=form("success", test="0"))
    assert r.status_code == 200 and r.text == "OK"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 0


async def test_test_payment_in_test_mode_credits_without_invoice(client, monkeypatch):
    """Test modunda (inceleme sureci) test odemesi kredi yazar ama gercek fatura kesilmez: para cekilmedi (132)."""
    import base64
    import hashlib
    import hmac
    from app.config import get_settings
    key, salt = "AbCdEfGhIjKlMnOp", "QrStUvWxYz012345"
    monkeypatch.setenv("N3_PAYTR_MERCHANT_ID", "123456")
    monkeypatch.setenv("N3_PAYTR_MERCHANT_KEY", key)
    monkeypatch.setenv("N3_PAYTR_MERCHANT_SALT", salt)
    monkeypatch.setenv("N3_PSP_TEST_MODE", "true")
    get_settings.cache_clear()
    cl = client
    await _verified(cl)
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": 10000, "billing": BILL, "phone": PH, "accept_terms": True,
                                                "method": "card"})
    assert r.status_code == 200, r.text
    oid = r.json()["merchant_oid"]
    h = base64.b64encode(hmac.new(key.encode(), (oid + salt + "success" + "10000").encode(), hashlib.sha256).digest()).decode()
    form = {"merchant_oid": oid, "status": "success", "total_amount": "10000", "hash": h, "test_mode": "1",
            "payment_type": "card", "currency": "TL", "payment_amount": "10000"}
    for _ in range(2):
        r = await cl.post("/v1/payments/callback/paytr", data=form)
        assert r.status_code == 200 and r.text == "OK"
    assert (await cl.get(f"/v1/credit/payments/{oid}")).json()["status"] == "succeeded"
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 10000
    with psycopg.connect(ADMIN) as c:
        row = c.execute("""SELECT p.invoice_status,
                                  (SELECT count(*) FROM core.jobs j WHERE j.job_type = 'invoice_issue' AND j.status = 'pending'
                                    AND j.payload ->> 'payment_id' = p.id::text)
                             FROM core.payments p WHERE p.merchant_oid = %s""", (oid,)).fetchone()
    assert row == ("none", 0)
    # fatura isci tarafinda da kesilmez
    from app.credit import worker
    monkeypatch.setenv("N3_INVOICE", "fake")
    get_settings.cache_clear()
    await worker.issue_invoices()
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT invoice_status, invoice_no FROM core.payments WHERE merchant_oid = %s", (oid,)).fetchone() == ("none", None)
    get_settings.cache_clear()


async def test_company_topup_over_withholding_limit_is_refused(client, monkeypatch):
    """Kurumsal alicida tevkifat sinirinin ustu (KDV dahil): fatura tevkifatli kesilmeli; otomatik fatura bunu yapmaz,
    siparis acilmaz (ozet, kart ve havale). Bireyde ve sinirda sorun yok."""
    from app.config import get_settings
    monkeypatch.setenv("N3_WITHHOLDING_LIMIT_KURUS", "10000")
    get_settings.cache_clear()
    cl = client
    await _verified(cl)
    company = {**BILL, "kind": "company", "name": "Örnek Ltd. Şti.", "tax_id": "1234567890", "tax_office": "Çankaya"}
    ask = {"amount_kurus": 25000, "billing": company, "phone": PH, "accept_terms": True}
    with psycopg.connect(ADMIN) as c:
        before = c.execute("SELECT count(*) FROM core.payments").fetchone()[0]
    for extra in ({}, {"method": "card"}, {"method": "eft", "payer": "Ali Veli"}):
        r = await cl.post("/v1/credit/topup", json={**ask, **extra})
        assert r.status_code == 422 and "tevkifat" in r.json()["detail"] and "100 TL" in r.json()["detail"], r.text
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT count(*) FROM core.payments").fetchone()[0] == before
    assert (await cl.post("/v1/credit/topup", json={**ask, "billing": BILL})).status_code == 200
    r = await cl.post("/v1/credit/topup", json={**ask, "amount_kurus": 10000})
    assert r.status_code == 200, r.text
    get_settings.cache_clear()
