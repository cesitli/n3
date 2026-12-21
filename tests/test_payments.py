"""Odeme kuruluslari (PayTR, iyzico): imza, istek bicimi, bildirim dogrulama, iade ve sorgu. Ag yok: istekler
httpx.MockTransport ile karsilanir. Imzalar kuruluslarin belgelerindeki formulle ayrica hesaplanip karsilastirilir."""
import base64
import hashlib
import hmac
import json
from urllib.parse import parse_qs

import httpx
import pytest

from app import payments
from app.payments.iyzico import IyzicoAdapter, auth_headers
from app.payments.paytr import PaytrAdapter

MID, KEY, SALT = "123456", "AbCdEfGhIjKlMnOp", "QrStUvWxYz012345"
REQ = payments.StartRequest(
    merchant_oid="N3ABCDEF0123456789", amount_kurus=25000, buyer_id="0193-aaaa", email="ayse@ornek.com",
    name="Ayşe Nur Yılmaz", phone="+905321112233", address="Atatürk Cad. No 1", city="Samsun", user_ip="85.1.2.3",
    basket_label="Hizmet kredisi 250 TL", ok_url="https://site/kredim?odeme=x", fail_url="https://site/kredim?odeme=x",
    callback_url="https://site/v1/payments/callback/iyzico")


def b64hmac(msg: str) -> str:
    return base64.b64encode(hmac.new(KEY.encode(), msg.encode(), hashlib.sha256).digest()).decode()


def paytr(handler, test_mode=False):
    return PaytrAdapter(MID, KEY, SALT, test_mode=test_mode, client=httpx.AsyncClient(
        base_url="https://www.paytr.com", transport=httpx.MockTransport(handler)))


def _form(req: httpx.Request) -> dict:
    return {k: v[0] for k, v in parse_qs(req.content.decode(), keep_blank_values=True).items()}


# --- PayTR ------------------------------------------------------------------------------------------------
async def test_paytr_token_request():
    seen = {}

    def handler(req):
        seen["path"], seen["form"] = req.url.path, _form(req)
        return httpx.Response(200, json={"status": "success", "token": "tok123"})

    co = await paytr(handler).start(REQ)
    assert co == payments.Checkout(kind="embed", url="https://www.paytr.com/odeme/guvenli/tok123")
    f = seen["form"]
    assert seen["path"] == "/odeme/api/get-token"
    assert f["payment_amount"] == "25000" and f["currency"] == "TL" and f["no_installment"] == "1"
    assert f["max_installment"] == "0" and f["test_mode"] == "0" and f["user_phone"] == "+905321112233"
    assert json.loads(base64.b64decode(f["user_basket"])) == [["Hizmet kredisi 250 TL", "250.00", 1]]
    hash_str = (MID + "85.1.2.3" + REQ.merchant_oid + REQ.email + "25000" + f["user_basket"] + "1" + "0" + "TL" + "0")
    assert f["paytr_token"] == b64hmac(hash_str + SALT)          # belgedeki formul (1. adim)
    assert "merchant_key" not in f and "merchant_salt" not in f   # gizli anahtar istekte gitmez


async def test_paytr_eft_request():
    seen = {}

    def handler(req):
        seen["form"] = _form(req)
        return httpx.Response(200, json={"status": "success", "token": "tok9"})

    co = await paytr(handler, test_mode=True).start(payments.StartRequest(**{**REQ.__dict__, "method": "eft"}))
    assert co == payments.Checkout(kind="embed", url="https://www.paytr.com/odeme/api/tok9")
    f = seen["form"]
    assert f["payment_type"] == "eft" and f["user_phone"] == "05321112233" and "user_basket" not in f
    # belgedeki formul (Havale/EFT iFrame API 1. adim)
    assert f["paytr_token"] == b64hmac(MID + "85.1.2.3" + REQ.merchant_oid + REQ.email + "25000" + "eft" + "1" + SALT)


async def test_paytr_token_failure():
    with pytest.raises(payments.PspError):
        await paytr(lambda r: httpx.Response(200, json={"status": "failed", "reason": "hata"})).start(REQ)
    with pytest.raises(payments.PspError):
        await paytr(lambda r: httpx.Response(200, json={"status": "success", "token": "t"})).start(
            payments.StartRequest(**{**REQ.__dict__, "email": "ayşe@ornek.com"}))


async def test_paytr_callback():
    ad = paytr(lambda r: httpx.Response(500))
    oid = REQ.merchant_oid
    good = {"merchant_oid": oid, "status": "success", "total_amount": "25000",
            "hash": b64hmac(oid + SALT + "success" + "25000"), "payment_type": "card", "currency": "TL"}
    r = await ad.verify_callback(good, {})
    assert r.ok and r.paid_kurus == 25000 and r.ack == "OK" and not r.test_mode and not r.browser
    for k, v in (("total_amount", "26000"), ("status", "failed"), ("merchant_oid", oid + "X"), ("hash", "x")):
        with pytest.raises(payments.InvalidCallback):
            await ad.verify_callback({**good, k: v}, {})
    failed = {"merchant_oid": oid, "status": "failed", "total_amount": "25000",
              "hash": b64hmac(oid + SALT + "failed" + "25000"), "failed_reason_code": "6",
              "failed_reason_msg": "Müşteri vazgeçti", "test_mode": "1"}
    r = await ad.verify_callback(failed, {})
    assert not r.ok and r.paid_kurus is None and r.failure.startswith("paytr 6") and r.test_mode


async def test_paytr_refund_and_query():
    seen = []

    def handler(req):
        f = _form(req)
        seen.append((req.url.path, f))
        if req.url.path == "/odeme/iade":
            return httpx.Response(200, json={"status": "success", "merchant_oid": f["merchant_oid"], "return_amount": f["return_amount"]})
        return httpx.Response(200, json={"status": "success", "payment_amount": "250.00", "payment_total": "250.00"})

    ad = paytr(handler)
    r = await ad.refund(REQ.merchant_oid, None, 12345, "0193-ab-cd")
    path, f = seen[-1]
    assert r.ok and path == "/odeme/iade" and f["return_amount"] == "123.45" and f["reference_no"] == "0193abcd"
    assert f["paytr_token"] == b64hmac(MID + REQ.merchant_oid + "123.45" + SALT)
    q = await ad.query(REQ.merchant_oid)
    path, f = seen[-1]
    assert q.ok and q.paid_kurus == 25000 and path == "/odeme/durum-sorgu"
    assert f["paytr_token"] == b64hmac(MID + REQ.merchant_oid + SALT)
    none = await paytr(lambda r: httpx.Response(200, json={"status": "error", "err_no": "004"})).query("N3X1234567")
    assert none is None


async def test_paytr_refund_errors_never_double_refund():
    r = await paytr(lambda req: (_ for _ in ()).throw(httpx.ConnectError("yok", request=req))).refund("N3A1234567", None, 100, "r1")
    assert not r.ok and not r.final and not r.uncertain          # istek gitmedi: yinelemek guvenli
    r = await paytr(lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("gec", request=req))).refund("N3A1234567", None, 100, "r1")
    assert not r.ok and r.uncertain                               # gitti ama yanit yok: elle bakilir
    r = await paytr(lambda req: httpx.Response(200, json={"status": "error", "err_no": "009", "err_msg": "tutar"})).refund("N3A1234567", None, 100, "r1")
    assert not r.ok and r.final and not r.uncertain and "009" in r.error


# --- iyzico -----------------------------------------------------------------------------------------------
def iyz(handler):
    return IyzicoAdapter("api-k", "sec-k", client=httpx.AsyncClient(base_url="https://api.iyzipay.com",
                                                                   transport=httpx.MockTransport(handler)))


def test_iyzico_auth_header():
    h = auth_headers("api-k", "sec-k", "/payment/detail", '{"a":1}', rnd="r123")
    sig = hmac.new(b"sec-k", b'r123/payment/detail{"a":1}', hashlib.sha256).hexdigest()
    assert h["x-iyzi-rnd"] == "r123"
    assert h["Authorization"] == "IYZWSv2 " + base64.b64encode(f"apiKey:api-k&randomKey:r123&signature:{sig}".encode()).decode()


async def test_iyzico_start_and_callback():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        # her istek imzali: imza govdeyle birlikte yeniden hesaplanir
        rnd = req.headers["x-iyzi-rnd"]
        sig = hmac.new(b"sec-k", (rnd + req.url.path + req.content.decode()).encode(), hashlib.sha256).hexdigest()
        assert req.headers["Authorization"] == "IYZWSv2 " + base64.b64encode(
            f"apiKey:api-k&randomKey:{rnd}&signature:{sig}".encode()).decode()
        seen.append((req.url.path, body))
        if req.url.path.endswith("/initialize/auth/ecom"):
            return httpx.Response(200, json={"status": "success", "token": "tk1", "paymentPageUrl": "https://pay.iyzico/x"})
        if body.get("token") == "sahte":
            return httpx.Response(200, json={"status": "failure", "errorCode": "5", "errorMessage": "token"})
        return httpx.Response(200, json={"status": "success", "paymentStatus": "SUCCESS", "fraudStatus": 1,
                                         "paidPrice": 250.0, "price": 250.0, "paymentId": "998877",
                                         "basketId": REQ.merchant_oid, "conversationId": REQ.merchant_oid})

    ad = iyz(handler)
    co = await ad.start(REQ)
    assert co.url == "https://pay.iyzico/x?iframe=true"
    body = seen[-1][1]
    assert body["price"] == body["paidPrice"] == "250.00" and body["basketId"] == REQ.merchant_oid
    assert body["buyer"]["name"] == "Ayşe Nur" and body["buyer"]["surname"] == "Yılmaz"
    assert body["basketItems"][0]["itemType"] == "VIRTUAL" and body["enabledInstallments"] == [1]
    assert body["callbackUrl"].endswith("/v1/payments/callback/iyzico")
    r = await ad.verify_callback({"token": "tk1"}, {})
    assert r.ok and r.paid_kurus == 25000 and r.psp_ref == "998877" and r.browser and r.merchant_oid == REQ.merchant_oid
    with pytest.raises(payments.InvalidCallback):
        await ad.verify_callback({"token": "sahte"}, {})          # imzasiz istek: sonuc kurulustan sorulur
    with pytest.raises(payments.InvalidCallback):
        await ad.verify_callback({"token": "<script>"}, {})


async def test_iyzico_pending_fraud_and_refund():
    def pending(req):
        return httpx.Response(200, json={"status": "success", "paymentStatus": "SUCCESS", "fraudStatus": 0,
                                         "paidPrice": "250.0", "basketId": REQ.merchant_oid})
    with pytest.raises(payments.InvalidCallback):               # inceleme suruyor: yazilmaz, mutabakat sorar
        await iyz(pending).verify_callback({"token": "tk1"}, {})
    assert await iyz(pending).query(REQ.merchant_oid) is None

    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"status": "success", "paymentId": "998877"})
    r = await iyz(handler).refund(REQ.merchant_oid, "998877", 12345, "op1")
    assert r.ok and seen[-1]["paymentId"] == "998877" and seen[-1]["price"] == "123.45"
    r = await iyz(handler).refund(REQ.merchant_oid, None, 100, "op1")
    assert not r.ok                                            # odeme numarasi yoksa iade denenmez
    r = await iyz(lambda req: httpx.Response(200, json={"status": "failure", "errorCode": "x", "retryable": True})).refund(
        REQ.merchant_oid, "998877", 100, "op1")
    assert not r.ok and not r.final


def test_amount_helpers():
    assert payments.tl_text(25000) == "250.00" and payments.tl_text(5) == "0.05"
    assert payments.to_kurus("250.0") == 25000 and payments.to_kurus(123.45) == 12345 and payments.to_kurus("10") == 1000
    for bad in ("abc", "-1", "NaN"):
        with pytest.raises(payments.PspError):
            payments.to_kurus(bad)
