"""Deneme odeme kurulusu (yalniz gelistirme ve test; N3_PSP=fake).

Gercek kurulus gibi davranir: formu ayri bir adrestedir ve odeme adiminin icinde (iframe) acilir, sonucu imzali
bildirimle (HMAC-SHA256) geri yollar. Boylece kredi yazma yolu (imza -> payment_settle) gercekle ayni sinanir.
Canlida acilmaz: anahtar en az 32 karakter olmali ve N3_PSP=fake ayrica secilmeli.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Mapping

from app.payments import (CallbackResult, Checkout, InvalidCallback, PaymentsOff, RefundResult, StartRequest)


def sign(secret: str, merchant_oid: str, status: str, amount_kurus: int) -> str:
    msg = f"{merchant_oid}|{status}|{amount_kurus}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


class FakeAdapter:
    name = "fake"

    def __init__(self, secret: str, base_url: str):
        if len(secret or "") < 32:
            raise PaymentsOff("deneme odeme anahtari (N3_PSP_FAKE_SECRET) en az 32 karakter olmali")
        self.secret = secret
        self.base_url = base_url.rstrip("/")

    async def start(self, req: StartRequest) -> Checkout:
        return Checkout(kind="embed", url=f"{self.base_url}/odeme/deneme/{req.merchant_oid}")

    def signed_form(self, merchant_oid: str, status: str, amount_kurus: int) -> dict[str, str]:
        """Deneme odeme sayfasinin gonderecegi alanlar (kurulusun bildirimi yerine)."""
        return {"merchant_oid": merchant_oid, "status": status, "total_amount": str(amount_kurus),
                "hash": sign(self.secret, merchant_oid, status, amount_kurus)}

    async def verify_callback(self, form: Mapping[str, str], headers: Mapping[str, str]) -> CallbackResult:
        oid = str(form.get("merchant_oid") or "")
        status = str(form.get("status") or "")
        raw_amount = str(form.get("total_amount") or "")
        got = str(form.get("hash") or "")
        if not oid.isalnum() or status not in ("success", "failed") or not raw_amount.isdigit():
            raise InvalidCallback("bicim")
        amount = int(raw_amount)
        if not hmac.compare_digest(got, sign(self.secret, oid, status, amount)):
            raise InvalidCallback("imza")
        ok = status == "success"
        return CallbackResult(merchant_oid=oid, ok=ok, paid_kurus=amount if ok else None,
                              psp_ref=f"fake-{oid}", failure=None if ok else "deneme: basarisiz", test_mode=True)

    async def refund(self, merchant_oid: str, psp_ref: str | None, amount_kurus: int, reference: str) -> RefundResult:
        return RefundResult(ok=True, psp_ref=f"fake-refund-{reference}")

    async def query(self, merchant_oid: str) -> CallbackResult | None:
        return None
