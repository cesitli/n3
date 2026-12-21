"""PayTR (asil odeme kurulusu; Anayasa 7, v1.9). Kaynak: dev.paytr.com iFrame API 1. ve 2. adim, Havale/EFT iFrame
API 1. ve 2. adim, Iade API, Durum Sorgu API.

Akis:
  1) get-token: sunucudan sunucuya; imza = base64(HMAC-SHA256(merchant_key, merchant_id + user_ip + merchant_oid +
     email + payment_amount + user_basket + no_installment + max_installment + currency + test_mode + merchant_salt)).
     Donen belirtecle https://www.paytr.com/odeme/guvenli/<token> odeme adiminin icinde (iframe) acilir (kart bilgisi
     orada girilir; bize hic ulasmaz).
     Havale/EFT ayni uca payment_type=eft ile gider; imzada sepet, taksit ve para birimi yoktur (merchant_id + user_ip
     + merchant_oid + email + payment_amount + payment_type + test_mode + merchant_salt) ve form
     https://www.paytr.com/odeme/api/<token> adresindedir. Musteri IBAN'i orada gorur, havalesini orada bildirir;
     sonuc bildirimi kartla ayni bicimdedir. Magazada ayrica yetki ister.
  2) Bildirim URL'si (magaza panelinde: https://<alan>/v1/payments/callback/paytr): PayTR sonucu POST eder,
     imza = base64(HMAC-SHA256(merchant_key, merchant_oid + merchant_salt + status + total_amount)). Yanit duz "OK";
     "OK" gelmezse PayTR dakikada bir yeniden dener. Ayni bildirim birden cok gelebilir (cekirdek ikinciyi yazmaz).
  Taksit kapali (no_installment=1): tahsil edilen tutar odenen tutara esit olmali; degilse odeme incelemeye duser.

Iade (kullanilmamis kredi): POST /odeme/iade, return_amount ondalik ('10.25'), reference_no ile; imza
base64(HMAC-SHA256(merchant_key, merchant_id + merchant_oid + return_amount + merchant_salt)).
Durum sorgu: POST /odeme/durum-sorgu; imza base64(HMAC-SHA256(merchant_key, merchant_id + merchant_oid + merchant_salt)).
Iade ve durum sorgu imzalari PayTR'nin ornek kodlariyla (magaza paneli) canliya cikmadan karsilastirilmalidir.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
from typing import Mapping

import httpx

from app.payments import (CallbackResult, Checkout, InvalidCallback, PaymentsOff, PspError, RefundResult,
                          StartRequest, not_sent, tl_text, to_kurus)

log = logging.getLogger("n3.payments.paytr")


def _sign(key: str, msg: str) -> str:
    return base64.b64encode(hmac.new(key.encode(), msg.encode(), hashlib.sha256).digest()).decode()


def basket(label: str, amount_kurus: int) -> str:
    """user_basket: base64(JSON [[ad, birim fiyat '250.00', adet]])."""
    return base64.b64encode(json.dumps([[label, tl_text(amount_kurus), 1]], ensure_ascii=False).encode()).decode()


class PaytrAdapter:
    name = "paytr"

    def __init__(self, merchant_id: str, merchant_key: str, merchant_salt: str, *, test_mode: bool = False,
                 base_url: str = "https://www.paytr.com", client: httpx.AsyncClient | None = None):
        if not (merchant_id and merchant_key and merchant_salt):
            raise PaymentsOff("PayTR icin N3_PAYTR_MERCHANT_ID, N3_PAYTR_MERCHANT_KEY, N3_PAYTR_MERCHANT_SALT gerekli")
        self.merchant_id, self.key, self.salt = merchant_id, merchant_key, merchant_salt
        self.test_mode = test_mode
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(base_url=self.base_url, timeout=20.0)

    # --- 1. adim: odeme sayfasi ---------------------------------------------------------------------
    def token_fields(self, req: StartRequest) -> dict[str, str]:
        amount = str(req.amount_kurus)
        user_basket = basket(req.basket_label, req.amount_kurus)
        no_inst, max_inst, currency, test = "1", "0", "TL", "1" if self.test_mode else "0"
        hash_str = (self.merchant_id + req.user_ip + req.merchant_oid + req.email + amount + user_basket
                    + no_inst + max_inst + currency + test)
        return {
            "merchant_id": self.merchant_id, "user_ip": req.user_ip, "merchant_oid": req.merchant_oid,
            "email": req.email, "payment_amount": amount, "paytr_token": _sign(self.key, hash_str + self.salt),
            "user_basket": user_basket, "debug_on": "0", "no_installment": no_inst, "max_installment": max_inst,
            "user_name": req.name[:60], "user_address": req.address[:400], "user_phone": req.phone[:20],
            "merchant_ok_url": req.ok_url, "merchant_fail_url": req.fail_url, "timeout_limit": "30",
            "currency": currency, "test_mode": test, "lang": "tr",
        }

    def eft_fields(self, req: StartRequest) -> dict[str, str]:
        amount, kind, test = str(req.amount_kurus), "eft", "1" if self.test_mode else "0"
        hash_str = self.merchant_id + req.user_ip + req.merchant_oid + req.email + amount + kind + test
        return {
            "merchant_id": self.merchant_id, "user_ip": req.user_ip, "merchant_oid": req.merchant_oid,
            "email": req.email, "payment_amount": amount, "payment_type": kind,
            "paytr_token": _sign(self.key, hash_str + self.salt), "user_name": req.name[:30],
            "user_phone": req.phone.replace("+90", "0", 1)[:11],     # belgede 11 hane
            "debug_on": "0", "timeout_limit": "30", "test_mode": test,
        }

    async def start(self, req: StartRequest) -> Checkout:
        eft = req.method == "eft"
        if not req.email.isascii():
            raise PspError("PayTR e-postada Turkce karakter kabul etmez")
        try:
            r = await self._client.post("/odeme/api/get-token", data=self.eft_fields(req) if eft else self.token_fields(req))
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PspError(f"paytr baglanti/yanit hatasi: {type(e).__name__}") from e
        if not isinstance(data, dict) or data.get("status") != "success" or not data.get("token"):
            reason = data.get("reason") if isinstance(data, dict) else None
            log.error("PayTR get-token basarisiz: HTTP %s %s", r.status_code, reason or "-")
            raise PspError("paytr odeme sayfasi acilamadi")
        return Checkout(kind="embed", url=f"{self.base_url}/odeme/{'api' if eft else 'guvenli'}/{data['token']}")

    # --- 2. adim: bildirim -------------------------------------------------------------------------------
    async def verify_callback(self, form: Mapping[str, str], headers: Mapping[str, str]) -> CallbackResult:
        oid = str(form.get("merchant_oid") or "")
        status = str(form.get("status") or "")
        total = str(form.get("total_amount") or "")
        got = str(form.get("hash") or "")
        if not (oid.isalnum() and oid.isascii()) or status not in ("success", "failed") or not total.isdigit():
            raise InvalidCallback("bicim")
        if not hmac.compare_digest(got.encode(), _sign(self.key, oid + self.salt + status + total).encode()):
            raise InvalidCallback("imza")
        ok = status == "success"
        failure = None
        if not ok:
            code = str(form.get("failed_reason_code") or "")
            msg = str(form.get("failed_reason_msg") or "")[:200]
            failure = f"paytr {code}: {msg}".strip()
        return CallbackResult(merchant_oid=oid, ok=ok, paid_kurus=int(total) if ok else None,
                              psp_ref=f"paytr:{oid}" if ok else None, failure=failure,
                              test_mode=str(form.get("test_mode") or "0") == "1", ack="OK")

    # --- iade ve durum sorgu ------------------------------------------------------------------------------
    async def refund(self, merchant_oid: str, psp_ref: str | None, amount_kurus: int, reference: str) -> RefundResult:
        amount = tl_text(amount_kurus)
        ref = "".join(c for c in reference if c.isalnum())[:64]
        body = {"merchant_id": self.merchant_id, "merchant_oid": merchant_oid, "return_amount": amount,
                "reference_no": ref,
                "paytr_token": _sign(self.key, self.merchant_id + merchant_oid + amount + self.salt)}
        try:
            r = await self._client.post("/odeme/iade", data=body)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            if not_sent(e):
                return RefundResult(ok=False, error=f"baglanti: {type(e).__name__}", final=False)
            return RefundResult(ok=False, error=f"yanit alinamadi: {type(e).__name__}", uncertain=True)
        if isinstance(data, dict) and data.get("status") == "success":
            return RefundResult(ok=True, psp_ref=f"paytr-iade:{ref}")
        err = f"{data.get('err_no', '')} {data.get('err_msg', '')}".strip() if isinstance(data, dict) else "yanit"
        log.error("PayTR iade basarisiz oid=%s: %s", merchant_oid, err)
        if r.status_code >= 500:
            return RefundResult(ok=False, error=f"HTTP {r.status_code}", uncertain=True)
        # 'failed': bu siparise ait basarili islem yok; 'error': istek hatasi. Ikisi de yinelemekle duzelmez.
        return RefundResult(ok=False, error=err[:200] or "paytr iade")

    async def query(self, merchant_oid: str) -> CallbackResult | None:
        body = {"merchant_id": self.merchant_id, "merchant_oid": merchant_oid,
                "paytr_token": _sign(self.key, self.merchant_id + merchant_oid + self.salt)}
        try:
            r = await self._client.post("/odeme/durum-sorgu", data=body)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PspError(f"paytr durum sorgu: {type(e).__name__}") from e
        if not isinstance(data, dict):
            raise PspError("paytr durum sorgu: yanit")
        if data.get("status") != "success":
            return None             # basarili odeme yok (ornek: err_no 004) ya da henuz sonuclanmadi
        # Tutar alanlarinin bicimi (ondalik TL) PayTR ornek ciktisiyla canliya cikmadan dogrulanmalidir.
        paid = to_kurus(data.get("payment_total", data.get("payment_amount")))
        return CallbackResult(merchant_oid=merchant_oid, ok=True, paid_kurus=paid, psp_ref=f"paytr:{merchant_oid}",
                              test_mode=str(data.get("test_mode") or "0") == "1")
