"""Yonetimden musteri odemesi (134) uctan uca.

Odeme istegi: finans yoneticisi numara, tutar ve aciklama yazar; o numarayi dogrulamis hesap Kredim'de gorur ve
kurulusun formuyla oder; kredi ve fatura isi her zamanki gibi yazilir. Baskasi goremez, odeyemez; iptal edilen ya da
odenen istek yeniden odenmez. Elle odeme kaydi: bir yonetici onerir, baska biri onaylar; kendi hesabina yazamaz."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg
import pytest

from tests.test_admin_settings_db import _as, _person, restore  # noqa: F401  (fikstur)
from tests.test_credit_db import ADMIN, BILL, PH, client  # noqa: F401  (fikstur)
from tests.test_flow_db import client as _client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _installed():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.admin_pay_requests()')").fetchone()[0]:
            pytest.skip("134_payment_requests.sql yuklu degil")


async def _ok(cl, method, path, body=None):
    r = await cl.request(method, path, json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def test_payment_request_is_paid_by_the_phone_owner(client, restore):  # noqa: F811
    _installed()
    cl = client
    boss, buyer, other = await _person(cl, "Finans Bir"), await _person(cl, "Alıcı Kişi"), await _person(cl, "Başka Kişi")
    restore.append(boss[1])
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SELECT core.admin_grant(%s, '{finance}')", (boss[1],))
    ask = {"phone": buyer[2], "amount_kurus": 12345, "note": "Özel ilan paketi", "days": 7}

    _as(cl, other)                                                     # yetkisiz
    assert (await cl.post("/v1/admin/pay-requests", json=ask)).status_code == 403

    _as(cl, boss)
    assert (await cl.post("/v1/admin/pay-requests", json={**ask, "phone": "12"})).status_code == 422
    assert (await cl.post("/v1/admin/pay-requests", json={**ask, "amount_kurus": 99_999_999})).status_code == 409   # ust sinir
    made = await _ok(cl, "POST", "/v1/admin/pay-requests", ask)
    rid = made["id"]
    assert made["account"] is True and made["link"].endswith(f"/kredim?istek={rid}")
    assert made["wa"].startswith("https://wa.me/90" + buyer[2][1:]) and "123,45" in made["text"]
    nobody = await _ok(cl, "POST", "/v1/admin/pay-requests", {**ask, "phone": "0599 000 00 01"})
    assert nobody["account"] is False                                  # hesap yok: giris yapinca gorur
    pr = (await _ok(cl, "GET", "/v1/admin/settings"))["pay_requests"]
    x = next(i for i in pr["links"] if i["id"] == rid)
    assert x["status"] == "open" and x["open"] and x["account"] and x["mine"] and x["link"] == made["link"]
    with psycopg.connect(ADMIN, autocommit=True) as c:                 # numara saklanmaz, izde aciklama yok
        row = c.execute("SELECT phone_hmac, note FROM core.payment_requests WHERE id = %s", (rid,)).fetchone()
        assert len(row[0]) == 32 and buyer[2][1:] not in str(row)
        log = c.execute("SELECT reason, payload FROM core.admin_log WHERE target_id = %s", (rid,)).fetchone()
        assert log[0] == "odeme istegi acildi" and log[1]["amount_kurus"] == 12345

    # baskasi gormez, odeyemez
    _as(cl, other)
    assert (await _ok(cl, "GET", "/v1/credit"))["requests"] == []
    pay = {"amount_kurus": 12345, "billing": BILL, "phone": PH, "accept_terms": True}
    r = await cl.post(f"/v1/credit/requests/{rid}/pay", json=pay)
    assert r.status_code == 404 and "ödeme isteği" in r.json()["detail"]

    # numaranin sahibi gorur ve oder
    _as(cl, buyer)
    mine = (await _ok(cl, "GET", "/v1/credit"))["requests"]
    assert [(m["id"], m["amount"], m["note"]) for m in mine] == [(rid, "123,45 TL", "Özel ilan paketi")]
    pre = await _ok(cl, "POST", f"/v1/credit/requests/{rid}/pay", pay)
    assert pre["checkout"] is None and pre["summary"]["total"] == "123,45 TL" and "bonus" not in pre["summary"]
    assert all(not m["direct"] for m in pre["methods"])
    assert (await cl.post(f"/v1/credit/requests/{rid}/pay", json={**pay, "amount_kurus": 10000})).status_code == 409
    assert (await cl.post("/v1/credit/topup", json=pay)).status_code == 400          # paket olmayan tutar yine kapali
    r = await _ok(cl, "POST", f"/v1/credit/requests/{rid}/pay", {**pay, "method": "card"})
    oid = r["merchant_oid"]
    assert (await cl.post(f"/odeme/deneme/{oid}", data={"status": "success"}, follow_redirects=False)).status_code == 303
    v = await _ok(cl, "GET", "/v1/credit")
    assert v["available_kurus"] == 12345 and v["requests"] == []
    p = v["payments"][0]
    assert p["status"] == "succeeded" and p["label"] == "Ödeme isteği" and p["invoice"] == "Fatura hazırlanıyor"
    r = await cl.post(f"/v1/credit/requests/{rid}/pay", json={**pay, "method": "card"})
    assert r.status_code == 404                                        # odenen istek yeniden odenmez

    _as(cl, boss)
    pr = (await _ok(cl, "GET", "/v1/admin/settings"))["pay_requests"]
    x = next(i for i in pr["links"] if i["id"] == rid)
    assert x["status"] == "paid" and not x["open"] and "link" not in x and x["paid_on"]
    assert (await cl.post(f"/v1/admin/pay-requests/{rid}/cancel", json={"reason": "artık gerek yok"})).status_code == 404

    # iptal edilen istek gorunmez, odenmez
    rid2 = (await _ok(cl, "POST", "/v1/admin/pay-requests", {**ask, "amount_kurus": 5000, "note": "Sponsorlu yer"}))["id"]
    assert (await cl.post(f"/v1/admin/pay-requests/{rid2}/cancel", json={"reason": ""})).status_code == 422
    await _ok(cl, "POST", f"/v1/admin/pay-requests/{rid2}/cancel", {"reason": "müşteri vazgeçti"})
    _as(cl, buyer)
    assert (await _ok(cl, "GET", "/v1/credit"))["requests"] == []
    assert (await cl.post(f"/v1/credit/requests/{rid2}/pay", json={**pay, "amount_kurus": 5000})).status_code == 404


async def test_manual_payment_needs_a_second_finance_admin(client, restore):  # noqa: F811
    _installed()
    cl = client
    boss, mate, buyer = await _person(cl, "Finans Bir"), await _person(cl, "Finans İki"), await _person(cl, "Nakit Ödeyen")
    restore += [boss[1], mate[1]]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SELECT core.admin_grant(%s, '{finance}')", (boss[1],))
        c.execute("SELECT core.admin_grant(%s, '{finance}')", (mate[1],))
    day = datetime.now(ZoneInfo("Europe/Istanbul")).date()        # cekirdek Istanbul gunuyle denetler
    today = day.isoformat()
    rec = {"phone": buyer[2], "amount_kurus": 7500, "method": "nakit", "received_on": today, "reference": "Makbuz 12",
           "payer": "Nakit Ödeyen", "billing": BILL, "note": "Ofiste elden ödendi"}

    _as(cl, boss)
    assert (await cl.post("/v1/admin/manual-payments", json={**rec, "phone": "0599 000 00 02"})).status_code == 404
    assert (await cl.post("/v1/admin/manual-payments", json={**rec, "phone": boss[2]})).status_code == 403     # kendine
    old = (day - timedelta(days=90)).isoformat()
    assert (await cl.post("/v1/admin/manual-payments", json={**rec, "received_on": old})).status_code == 422
    big = {**rec, "amount_kurus": 2_000_000, "billing": {**BILL, "kind": "company", "tax_id": "1234567890", "tax_office": "Çankaya"}}
    r = await cl.post("/v1/admin/manual-payments", json=big)
    assert r.status_code == 422 and "tevkifat" in r.json()["detail"]
    mid = (await _ok(cl, "POST", "/v1/admin/manual-payments", rec))["id"]
    m = next(i for i in (await _ok(cl, "GET", "/v1/admin/settings"))["pay_requests"]["manual"] if i["id"] == mid)
    assert m["status"] == "proposed" and m["mine"] and m["account"] == "Nakit Ödeyen" and m["method"] == "Nakit"
    r = await cl.post(f"/v1/admin/manual-payments/{mid}/decide", json={"accept": True})
    assert r.status_code == 403 and "başka bir finans" in r.json()["detail"]                       # oneren onaylayamaz

    _as(cl, buyer)
    assert (await _ok(cl, "GET", "/v1/credit"))["available_kurus"] == 0                           # onaysiz kredi yok

    _as(cl, mate)
    v = await _ok(cl, "GET", "/v1/admin/settings")
    assert v["pay_requests"]["waiting"] >= 1
    await _ok(cl, "POST", f"/v1/admin/manual-payments/{mid}/decide", {"accept": True, "reason": "kasada gördüm"})
    r = await cl.post(f"/v1/admin/manual-payments/{mid}/decide", json={"accept": True})
    assert r.status_code == 404                                                                  # iki kez yazilmaz
    m = next(i for i in (await _ok(cl, "GET", "/v1/admin/settings"))["pay_requests"]["manual"] if i["id"] == mid)
    assert m["status"] == "approved" and m["code"] and m["decided_by"] == "Finans İki"

    _as(cl, buyer)
    v = await _ok(cl, "GET", "/v1/credit")
    assert v["available_kurus"] == 7500 and v["payments"][0]["label"] == "Elle kayıt"
    assert v["payments"][0]["invoice"] == "Fatura hazırlanıyor" and v["payments"][0]["by_transfer"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        p = c.execute("""SELECT psp, purpose, status, psp_ref, payer_name, bonus_kurus FROM core.payments
                          WHERE request_id = %s""", (mid,)).fetchone()
        assert p[:3] == ("havale", "request", "succeeded") and p[3].startswith("elle:nakit:") and p[4] == "Nakit Ödeyen" and p[5] == 0
        assert c.execute("""SELECT count(*) FROM core.jobs j JOIN core.payments p ON p.id = (j.payload ->> 'payment_id')::uuid
                             WHERE j.job_type = 'invoice_issue' AND p.request_id = %s""", (mid,)).fetchone()[0] == 1
        acts = [a for (a,) in c.execute("""SELECT action FROM core.admin_log WHERE target_id = %s OR payload ->> 'request' = %s
                                            ORDER BY created_at""", (mid, mid))]
        assert acts == ["manual.propose", "manual.approve"]

    # ret: gerekce zorunlu; hesap sahibi kendi kaydina karar veremez
    _as(cl, boss)
    mid2 = (await _ok(cl, "POST", "/v1/admin/manual-payments", {**rec, "method": "havale", "note": "Bankaya geldi"}))["id"]
    _as(cl, mate)
    assert (await cl.post(f"/v1/admin/manual-payments/{mid2}/decide", json={"accept": False})).status_code == 422
    await _ok(cl, "POST", f"/v1/admin/manual-payments/{mid2}/decide", {"accept": False, "reason": "hesapta göremedim"})
    mid3 = (await _ok(cl, "POST", "/v1/admin/manual-payments", {**rec, "phone": boss[2]}))["id"]
    _as(cl, boss)
    r = await cl.post(f"/v1/admin/manual-payments/{mid3}/decide", json={"accept": True})
    assert r.status_code == 403
    _as(cl, buyer)
    assert (await _ok(cl, "GET", "/v1/credit"))["available_kurus"] == 7500
