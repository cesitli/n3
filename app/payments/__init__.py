"""Odeme kurulusu (PSP) adaptorleri (Anayasa 7.2; 053).

Kural: kredi yalniz odeme kurulusunun IMZALI bildirimi dogrulandiktan sonra olusur. Kullanicinin "basarili"
sayfasina donmesi hicbir sey yazmaz. Kart bilgisi platforma hic ulasmaz: kurulusun kendi sayfasi (iFrame /
odeme formu) kullanilir.

Her adaptor dort is yapar:
  start(...)            -> odeme sayfasi (yonlendirme adresi ya da iFrame anahtari)
  verify_callback(...)  -> imzayi sabit zamanli karsilastirmayla dogrular, sonucu dondurur (imza bozuksa hata)
  refund(...)           -> partinin kullanilmamis kismini ayni odemeye iade eder
  query(...)            -> bildirim gelmeyen odemenin durumunu sorar (mutabakat)

Hangi adaptorun calisacagi ayardir (N3_PSP); anahtarlar ortam degiskenindedir.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Mapping, Protocol

from app.config import get_settings


class PaymentsOff(RuntimeError):
    """N3_PSP=off ya da adaptor ayarlari eksik: kredi yukleme kapali."""


class InvalidCallback(ValueError):
    """Bildirim imzasi ya da bicimi gecersiz: hicbir sey yazilmaz."""


@dataclass(frozen=True)
class StartRequest:
    merchant_oid: str
    amount_kurus: int
    email: str
    name: str
    user_ip: str
    basket_label: str
    ok_url: str
    fail_url: str


@dataclass(frozen=True)
class Checkout:
    kind: str                 # 'redirect' | 'iframe'
    url: str                  # yonlendirme adresi ya da iFrame kaynagi


@dataclass(frozen=True)
class CallbackResult:
    merchant_oid: str
    ok: bool
    paid_kurus: int | None
    psp_ref: str | None
    failure: str | None = None
    test_mode: bool = False
    ack: str = "OK"           # kurulusun bekledigi yanit govdesi
    extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RefundResult:
    ok: bool
    psp_ref: str | None = None
    error: str | None = None


class Adapter(Protocol):
    name: str

    async def start(self, req: StartRequest) -> Checkout: ...

    def verify_callback(self, form: Mapping[str, str], headers: Mapping[str, str]) -> CallbackResult: ...

    async def refund(self, merchant_oid: str, amount_kurus: int, reference: str) -> RefundResult: ...

    async def query(self, merchant_oid: str) -> CallbackResult | None: ...


def new_merchant_oid() -> str:
    """Bizim tekil siparis numaramiz: harf ve rakam, 32 karakter (PayTR: alfanumerik, en cok 64)."""
    return "N3" + secrets.token_hex(15).upper()


def adapter(name: str | None = None) -> Adapter:
    s = get_settings()
    name = (name or s.psp or "off").lower()
    if name == "fake":
        from app.payments.fake import FakeAdapter
        return FakeAdapter(s.psp_fake_secret, s.public_base_url)
    raise PaymentsOff(f"odeme kurulusu kapali ya da bilinmiyor: {name}")


def enabled() -> bool:
    try:
        adapter()
    except PaymentsOff:
        return False
    return True
