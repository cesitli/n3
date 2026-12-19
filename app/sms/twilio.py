"""Twilio Programmable Messaging: POST /2010-04-01/Accounts/{AccountSid}/Messages.json (Basic yetki, form).

Kodu cekirdek uretir; Twilio yalniz metni iletir (Twilio Verify kendi kodunu urettigi icin kullanilmaz).
Gonderici: N3_TWILIO_MESSAGING_SERVICE_SID (onerilen) ya da N3_TWILIO_FROM (kayitli alfanumerik baslik).
Turkiye: alfanumerik baslik on kaydi zorunlu (~2 hafta); kayitsiz basliklar 18.11.2026'dan beri engellenir,
numara (long code) desteklenmez. Basari: HTTP 201 {"sid": "SM..."}; hata: {"code": 21211, "message": ...}.
"""
from __future__ import annotations

import logging

import httpx

from app.config import get_settings
from app.sms.base import SmsError

log = logging.getLogger("n3.sms")

_ERRORS = {
    20003: "Account SID / Auth Token hatali",
    21211: "numara gecersiz",
    21408: "Turkiye icin gonderim izni kapali (Console > Messaging > Geo permissions)",
    21606: "gonderici (From) bu hesaba ait degil ya da gecersiz",
    21608: "deneme hesabi: yalniz dogrulanmis numaralara gonderir",
    21610: "alici SMS'i engellemis (STOP)",
    21612: "bu gonderici bu numaraya ulasamaz",
    21614: "numara cep telefonu degil",
    30007: "operator filtresi (kayitsiz baslik ya da icerik)",
}


class TwilioSms:
    name = "twilio"

    def __init__(self) -> None:
        s = get_settings()
        if not (s.twilio_account_sid and s.twilio_auth_token):
            raise RuntimeError("Twilio icin N3_TWILIO_ACCOUNT_SID ve N3_TWILIO_AUTH_TOKEN gerekli")
        if not (s.twilio_messaging_service_sid or s.twilio_from):
            raise RuntimeError("Twilio icin N3_TWILIO_MESSAGING_SERVICE_SID ya da N3_TWILIO_FROM gerekli")
        self._path = f"/2010-04-01/Accounts/{s.twilio_account_sid}/Messages.json"
        self._sender = ({"MessagingServiceSid": s.twilio_messaging_service_sid} if s.twilio_messaging_service_sid
                        else {"From": s.twilio_from})
        self._client = httpx.AsyncClient(base_url=s.twilio_base_url, timeout=10.0,
                                         auth=(s.twilio_account_sid, s.twilio_auth_token))

    async def send(self, to_e164: str, text: str) -> str:
        if not to_e164.startswith("+90"):
            raise SmsError("yalniz +90")
        try:
            r = await self._client.post(self._path, data={"To": to_e164, "Body": text, **self._sender})
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SmsError(f"twilio baglanti/yanit hatasi: {type(e).__name__}") from e
        if not isinstance(data, dict):
            data = {}
        if r.status_code >= 400 or not data.get("sid") or data.get("status") == "failed":
            code = data.get("code") or data.get("error_code")
            reason = _ERRORS.get(code) if isinstance(code, int) else None
            log.error("Twilio SMS basarisiz: HTTP %s kod %s (%s)", r.status_code, code or "-",
                      reason or data.get("message") or "bilinmiyor")
            raise SmsError(f"twilio kod {code or r.status_code}")
        return str(data["sid"])
