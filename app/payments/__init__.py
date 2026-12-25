"""Odeme kurulusu (PSP) adaptorleri (Anayasa 7.2; 055).

Kural: kredi yalniz odeme kurulusunun DOGRULANMIS bildirimiyle olusur. Kullanicinin "basarili" sayfasina donmesi
hicbir sey yazmaz. Kart bilgisi platforma hic ulasmaz: kurulusun kendi formu odeme adiminin icinde (iframe) acilir.

Her adaptor dort is yapar:
  start(...)            -> secilen odeme sekli icin kurulusun formunun adresi
  verify_callback(...)  -> bildirimi dogrular (PayTR: imza; iyzico: belirteci kurulusa sorar), sonucu dondurur.
                           Dogrulanamazsa InvalidCallback: hicbir sey yazilmaz.
  refund(...)           -> partinin kullanilmamis kismini ayni odemeye iade eder
  query(...)            -> bildirimi gelmeyen odemenin durumunu sorar (mutabakat)

Birden cok kurulus ayni anda kurulu olabilir (Anayasa 7, v1.9: PayTR asil, iyzico yedek). Yeni odemenin kurulusu ve
musteriye acik sekiller app/payments/settings.py ile okunur; anahtarlari girilmis her kurulusun bildirimi, iadesi ve sorgusu calismaya devam eder.
Boylece asil kurulus degistirilince yarim kalan odemeler kaybolmaz.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Mapping, Protocol

from app.config import get_settings

NAMES = ("paytr", "iyzico", "fake")

# Adaptorlerin alabildigi odeme sekilleri. Hangisinin acik oldugu ayardan gelir (app/payments/settings.py).
# "off": kurulus henuz secilmemis; asil kurulusun sekilleri gosterilir, odeme alinmaz.
CAPABILITIES: dict[str, tuple[str, ...]] = {
    "paytr": ("card", "eft"), "iyzico": ("card",), "fake": ("card", "eft"), "off": ("card", "eft")}


class PaymentsOff(RuntimeError):
    """N3_PSP=off ya da adaptor ayarlari eksik: kredi yukleme kapali."""


class InvalidCallback(ValueError):
    """Bildirim imzasi ya da bicimi gecersiz: hicbir sey yazilmaz."""


class PspError(RuntimeError):
    """Kurulusa ulasilamadi ya da beklenmeyen yanit. sent=False: istek kurulusa hic ulasmadi (yinelemek guvenli)."""

    def __init__(self, msg: str, *, sent: bool = True):
        super().__init__(msg)
        self.sent = sent


def not_sent(e: Exception) -> bool:
    """Baglanti kurulamadi: istek kurulusa ulasmadi, yinelemek cift islem dogurmaz."""
    import httpx
    return isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))


@dataclass(frozen=True)
class StartRequest:
    merchant_oid: str
    amount_kurus: int
    buyer_id: str             # hesabin kimligi (kurulus musteri numarasi olarak gorur)
    email: str
    name: str
    phone: str                # +905XXXXXXXXX (yalniz kuruluşa gider, saklanmaz)
    address: str
    city: str
    user_ip: str
    basket_label: str
    ok_url: str
    fail_url: str
    callback_url: str         # kurulusun sonucu gonderecegi adres (iyzico tarayiciyi buraya yollar)
    method: str = "card"      # CAPABILITIES anahtari


@dataclass(frozen=True)
class Checkout:
    kind: str                 # 'embed': odeme adiminin icinde iframe ile acilir
    url: str


@dataclass(frozen=True)
class CallbackResult:
    merchant_oid: str
    ok: bool
    paid_kurus: int | None
    psp_ref: str | None
    failure: str | None = None
    test_mode: bool = False
    ack: str = "OK"           # kurulusun bekledigi yanit govdesi
    browser: bool = False     # bildirimi kullanicinin tarayicisi getirdi: yanit yerine Kredim'e yonlendirilir
    extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RefundResult:
    ok: bool
    psp_ref: str | None = None
    error: str | None = None
    final: bool = True        # False: istek kurulusa ulasmadi, yeniden denemek guvenli
    uncertain: bool = False   # istek gitti ama yanit alinamadi: iade olmus olabilir, elle bakilir (cift iade olmasin)


class Adapter(Protocol):
    name: str

    async def start(self, req: StartRequest) -> Checkout: ...

    async def verify_callback(self, form: Mapping[str, str], headers: Mapping[str, str]) -> CallbackResult: ...

    async def refund(self, merchant_oid: str, psp_ref: str | None, amount_kurus: int, reference: str) -> RefundResult: ...

    async def query(self, merchant_oid: str) -> CallbackResult | None: ...


def new_merchant_oid() -> str:
    """Bizim tekil siparis numaramiz: harf ve rakam, 32 karakter (PayTR: alfanumerik, en cok 64)."""
    return "N3" + secrets.token_hex(15).upper()


def tl_text(kurus: int) -> str:
    """Kurus -> kuruluslarin ondalik yazimi: 25000 -> '250.00'."""
    return f"{kurus // 100}.{kurus % 100:02d}"


def to_kurus(v: object) -> int:
    """Kurulusun ondalik tutari ('250.0', 250, '250.00') -> kurus. Bozuksa PspError."""
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError) as e:
        raise PspError("tutar okunamadi") from e
    if not d.is_finite() or d < 0:
        raise PspError("tutar okunamadi")
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def adapter(name: str, *, test_mode: bool | None = None) -> Adapter:
    """Adi verilen kurulus. test_mode verilmezse .env'deki (N3_PSP_TEST_MODE). Anahtari eksikse PaymentsOff."""
    s = get_settings()
    if name == "fake":
        from app.payments.fake import FakeAdapter
        return FakeAdapter(s.psp_fake_secret, s.public_base_url)
    if name == "paytr":
        from app.payments.paytr import PaytrAdapter
        return PaytrAdapter(s.paytr_merchant_id, s.paytr_merchant_key, s.paytr_merchant_salt,
                            test_mode=s.psp_test_mode if test_mode is None else test_mode,
                            base_url=s.paytr_base_url)
    if name == "iyzico":
        from app.payments.iyzico import IyzicoAdapter
        return IyzicoAdapter(s.iyzico_api_key, s.iyzico_secret_key, base_url=s.iyzico_base_url,
                             identity_number=s.iyzico_identity_number)
    raise PaymentsOff(f"odeme kurulusu kapali ya da bilinmiyor: {name}")


def configured(name: str) -> bool:
    """Bu kurulusun anahtarlari girilmis mi (bildirim, iade ve sorgu icin)."""
    try:
        adapter(name)
    except PaymentsOff:
        return False
    return True
