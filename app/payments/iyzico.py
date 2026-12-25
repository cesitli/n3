"""iyzico (yedek odeme kurulusu; Anayasa 7, v1.9). Kaynak: docs.iyzico.com (Checkout Form initialize / retrieve,
HMACSHA256 kimlik dogrulama, Refund V2, Retrieve Payment Result).

Kimlik: Authorization: "IYZWSv2 " + base64("apiKey:<k>&randomKey:<r>&signature:<hex HMAC-SHA256(secretKey,
randomKey + uri.path + govde)>"), x-iyzi-rnd: <r>.

Akis:
  1) checkoutform/initialize: conversationId = basketId = bizim siparis numaramiz. Donen paymentPageUrl,
     sonuna iframe=true eklenerek odeme adiminin icinde acilir (kart bilgisi iyzico'nun formunda girilir).
  2) iyzico kullanicinin tarayicisini callbackUrl'e (POST, token ile) gonderir. Bu istek IMZASIZDIR; bu yuzden
     sonuca guvenilmez: token ile sunucudan sunucuya checkoutform/auth/ecom/detail sorulur ve yalniz o yanit
     yazilir (paymentStatus SUCCESS ve fraudStatus 1). Sonra cerceve donus sayfasina gider.
  Kullanici sayfayi kapatirsa bildirim gelmez: mutabakat isi /payment/detail (paymentConversationId) ile sorar.

Iade: /v2/payment/refund, paymentId ve ondalik tutar ile (kismi iade olur).
Kimlik numarasi: iyzico alici icin zorunlu ister; platform TCKN toplamaz (055). N3_IYZICO_IDENTITY_NUMBER ile
sabit bir deger gonderilir; bu, iyzico ile isyeri sozlesmesinde teyit edilmelidir.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from typing import Any, Mapping

import httpx

from app.payments import (CallbackResult, Checkout, InvalidCallback, PaymentsOff, PspError, RefundResult,
                          StartRequest, not_sent, tl_text, to_kurus)

log = logging.getLogger("n3.payments.iyzico")


def auth_headers(api_key: str, secret_key: str, path: str, body: str, rnd: str | None = None) -> dict[str, str]:
    rnd = rnd or secrets.token_hex(12)
    sig = hmac.new(secret_key.encode(), (rnd + path + body).encode(), hashlib.sha256).hexdigest()
    token = base64.b64encode(f"apiKey:{api_key}&randomKey:{rnd}&signature:{sig}".encode()).decode()
    return {"Authorization": f"IYZWSv2 {token}", "x-iyzi-rnd": rnd, "Content-Type": "application/json"}


def _split_name(full: str) -> tuple[str, str]:
    parts = full.split()
    if len(parts) < 2:
        return full, full
    return " ".join(parts[:-1]), parts[-1]


class IyzicoAdapter:
    name = "iyzico"

    def __init__(self, api_key: str, secret_key: str, *, base_url: str = "https://api.iyzipay.com",
                 identity_number: str = "", client: httpx.AsyncClient | None = None):
        if not (api_key and secret_key):
            raise PaymentsOff("iyzico icin N3_IYZICO_API_KEY ve N3_IYZICO_SECRET_KEY gerekli")
        self.api_key, self.secret = api_key, secret_key
        self.identity_number = identity_number or "11111111111"
        self._client = client or httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=20.0)

    async def _post(self, path: str, payload: dict[str, Any]) -> dict:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            r = await self._client.post(path, content=body.encode(), headers=auth_headers(self.api_key, self.secret, path, body))
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PspError(f"iyzico baglanti/yanit hatasi: {type(e).__name__}", sent=not not_sent(e)) from e
        if not isinstance(data, dict):
            raise PspError("iyzico yanit")
        return data

    def init_payload(self, req: StartRequest) -> dict[str, Any]:
        price = tl_text(req.amount_kurus)
        first, last = _split_name(req.name)
        address = {"contactName": req.name[:100], "city": req.city, "country": "Turkey", "address": req.address[:300]}
        return {
            "locale": "tr", "conversationId": req.merchant_oid, "price": price, "paidPrice": price, "currency": "TRY",
            "basketId": req.merchant_oid, "paymentGroup": "PRODUCT", "callbackUrl": req.callback_url,
            "enabledInstallments": [1],
            "buyer": {"id": req.buyer_id, "name": first[:50], "surname": last[:50], "identityNumber": self.identity_number,
                      "email": req.email, "gsmNumber": req.phone, "registrationAddress": req.address[:300],
                      "city": req.city, "country": "Turkey", "ip": req.user_ip},
            "billingAddress": address,
            "basketItems": [{"id": "hizmet-kredisi", "name": req.basket_label[:100], "category1": "Hizmet kredisi",
                             "itemType": "VIRTUAL", "price": price}],
        }

    async def start(self, req: StartRequest) -> Checkout:
        data = await self._post("/payment/iyzipos/checkoutform/initialize/auth/ecom", self.init_payload(req))
        if data.get("status") != "success" or not data.get("paymentPageUrl"):
            log.error("iyzico initialize basarisiz: %s %s", data.get("errorCode"), data.get("errorMessage"))
            raise PspError("iyzico odeme sayfasi acilamadi")
        url = str(data["paymentPageUrl"])
        return Checkout(kind="embed", url=url + ("&" if "?" in url else "?") + "iframe=true")

    def _result(self, data: dict, oid_hint: str | None = None) -> CallbackResult | None:
        """Kurulusun odeme yaniti -> sonuc. Sonuclanmamissa (dolandiricilik incelemesi vb.) None."""
        oid = str(data.get("basketId") or data.get("conversationId") or oid_hint or "")
        if not (oid.isalnum() and oid.isascii()):
            raise InvalidCallback("siparis")
        st = str(data.get("paymentStatus") or "")
        if data.get("status") == "success" and st == "SUCCESS" and data.get("fraudStatus") == 1:
            return CallbackResult(merchant_oid=oid, ok=True, paid_kurus=to_kurus(data.get("paidPrice")),
                                  psp_ref=str(data.get("paymentId") or "") or None, browser=True)
        if st == "FAILURE" or data.get("fraudStatus") == -1:
            return CallbackResult(merchant_oid=oid, ok=False, paid_kurus=None, psp_ref=None, browser=True,
                                  failure=f"iyzico {data.get('errorCode') or ''}: {str(data.get('errorMessage') or '')[:200]}".strip())
        return None

    async def verify_callback(self, form: Mapping[str, str], headers: Mapping[str, str]) -> CallbackResult:
        token = str(form.get("token") or "")
        if not token or len(token) > 200 or not all(c.isalnum() or c in "-_" for c in token):
            raise InvalidCallback("bicim")
        data = await self._post("/payment/iyzipos/checkoutform/auth/ecom/detail", {"locale": "tr", "token": token})
        if data.get("status") != "success" and not data.get("basketId"):
            raise InvalidCallback("belirtec")      # sahte ya da suresi gecmis belirtec: hicbir sey yazilmaz
        res = self._result(data)
        if res is None:
            raise InvalidCallback("sonuclanmadi")  # inceleme suruyor: mutabakat sonra sorar
        return res

    async def refund(self, merchant_oid: str, psp_ref: str | None, amount_kurus: int, reference: str) -> RefundResult:
        if not psp_ref:
            return RefundResult(ok=False, error="iyzico odeme numarasi yok")
        try:
            data = await self._post("/v2/payment/refund", {"locale": "tr", "conversationId": reference[:64],
                                                           "paymentId": psp_ref, "price": tl_text(amount_kurus),
                                                           "currency": "TRY"})
        except PspError as e:
            if e.sent:
                return RefundResult(ok=False, error=str(e), uncertain=True)
            return RefundResult(ok=False, error=str(e), final=False)
        if data.get("status") == "success":
            return RefundResult(ok=True, psp_ref=f"iyzico-iade:{data.get('paymentId') or psp_ref}")
        log.error("iyzico iade basarisiz oid=%s: %s %s", merchant_oid, data.get("errorCode"), data.get("errorMessage"))
        # retryable: iyzico islemin yapilmadigini ve yinelenebilecegini soyluyor.
        return RefundResult(ok=False, error=f"{data.get('errorCode') or ''} {data.get('errorMessage') or ''}".strip()[:200],
                            final=not data.get("retryable", False))

    async def query(self, merchant_oid: str) -> CallbackResult | None:
        data = await self._post("/payment/detail", {"locale": "tr", "paymentConversationId": merchant_oid})
        if data.get("status") != "success":
            return None
        res = self._result(data, merchant_oid)
        if res is not None and res.merchant_oid != merchant_oid:
            raise PspError("iyzico sorgu: siparis tutmuyor")
        return res
