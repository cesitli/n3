"""SMS saglayici arayuzu.

Kodu (OTP) cekirdek uretir ve dogrular; saglayici yalniz metni iletir. Boylece saglayici
degisince dogrulama mantigi, deneme sinirlari ve kayitlar degismez.
  none    : SMS kapali (varsayilan). "Telefonla kaydet" gorunur ama acilmaz.
  console : GELISTIRME. Kod gonderilmez, sunucu gunlugune yazilir (journalctl -u n3 | grep n3.sms).
  netgsm  : Netgsm OTP hatti (/sms/rest/v2/otp).
  twilio  : Twilio Programmable Messaging (kayitli alfanumerik baslik gerekir).
  twilio_verify : Twilio Verify; kodu Twilio uretir ve dogrular (saglayicida remote_code=True, check()).
"""
from __future__ import annotations

import logging
from typing import Protocol

from app.config import get_settings

log = logging.getLogger("n3.sms")


class SmsError(Exception):
    """Gonderim basarisiz. Mesaj kullaniciya gosterilmez; gunluge yazilir."""


class SmsProvider(Protocol):
    name: str

    async def send(self, to_e164: str, text: str) -> str:
        """Metni gonderir, saglayicinin is kimligini (varsa) dondurur. Hata: SmsError."""
        ...


_provider: SmsProvider | None = None


def _build() -> SmsProvider | None:
    name = (get_settings().sms_provider or "none").strip().lower()
    if name == "none":
        return None
    if name == "console":
        from app.sms.console import ConsoleSms
        log.warning("SMS saglayicisi: console (GELISTIRME). Kodlar gonderilmez, gunluge yazilir.")
        return ConsoleSms()
    if name == "netgsm":
        from app.sms.netgsm import NetgsmSms
        return NetgsmSms()
    if name == "twilio":
        from app.sms.twilio import TwilioSms
        return TwilioSms()
    if name == "twilio_verify":
        from app.sms.twilio import TwilioVerifySms
        return TwilioVerifySms()
    raise RuntimeError(f"bilinmeyen N3_SMS_PROVIDER: {name}")


def get_sms_provider() -> SmsProvider | None:
    global _provider
    if _provider is None:
        _provider = _build()
    return _provider


def set_sms_provider(p: SmsProvider | None) -> None:
    """Testler icin: saglayiciyi degistirir (None: ayardan yeniden kurulur)."""
    global _provider
    _provider = p


def sms_enabled() -> bool:
    return (get_settings().sms_provider or "none").strip().lower() != "none"
