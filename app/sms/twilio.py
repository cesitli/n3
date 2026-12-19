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


class TwilioVerifySms:
    """Twilio Verify: kodu Twilio uretir, gonderir ve dogrular (N3_SMS_PROVIDER=twilio_verify).

    POST https://verify.twilio.com/v2/Services/{VA...}/Verifications  (To, Channel=sms, Locale=tr) -> {"sid": "VE..."}
    POST .../VerificationCheck (VerificationSid, Code) -> {"status": "approved"|"pending"}; 404 = suresi doldu/kullanildi.
    Cekirdek yine sinirlari, deneme sayisini ve kayitlari tutar; yalniz kodun kendisi Twilio'dadir.
    Gonderici: Verify'in genel basliklari ya da servise baglanan kayitli alfanumerik baslik.
    """
    name = "twilio_verify"
    remote_code = True

    def __init__(self) -> None:
        s = get_settings()
        if not (s.twilio_account_sid and s.twilio_auth_token and s.twilio_verify_service_sid):
            raise RuntimeError("Twilio Verify icin N3_TWILIO_ACCOUNT_SID, N3_TWILIO_AUTH_TOKEN, "
                               "N3_TWILIO_VERIFY_SERVICE_SID gerekli")
        self._base = f"/v2/Services/{s.twilio_verify_service_sid}"
        self._client = httpx.AsyncClient(base_url=s.twilio_verify_base_url, timeout=10.0,
                                         auth=(s.twilio_account_sid, s.twilio_auth_token))

    async def _post(self, path: str, data: dict) -> tuple[int, dict]:
        try:
            r = await self._client.post(self._base + path, data=data)
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SmsError(f"twilio verify baglanti/yanit hatasi: {type(e).__name__}") from e
        return r.status_code, body if isinstance(body, dict) else {}

    async def send(self, to_e164: str, text: str) -> str:
        """text kullanilmaz: metni Twilio Verify sablonu belirler."""
        if not to_e164.startswith("+90"):
            raise SmsError("yalniz +90")
        status, data = await self._post("/Verifications", {"To": to_e164, "Channel": "sms", "Locale": "tr"})
        if status >= 400 or not data.get("sid"):
            code = data.get("code")
            reason = (_VERIFY_ERRORS.get(code) or _ERRORS.get(code)) if isinstance(code, int) else None
            log.error("Twilio Verify gonderim basarisiz: HTTP %s kod %s (%s)", status, code or "-",
                      reason or data.get("message") or "bilinmiyor")
            raise SmsError(f"twilio verify kod {code or status}")
        return str(data["sid"])

    async def check(self, ref: str, code: str) -> bool | None:
        """True: dogru. False: yanlis. None: dogrulama artik yok (suresi doldu, kullanildi ya da deneme bitti)."""
        status, data = await self._post("/VerificationCheck", {"VerificationSid": ref, "Code": code})
        if status == 404:
            return None
        if status >= 400:
            log.error("Twilio Verify kontrol basarisiz: HTTP %s kod %s (%s)", status, data.get("code") or "-",
                      data.get("message") or "bilinmiyor")
            raise SmsError(f"twilio verify kontrol {data.get('code') or status}")
        return data.get("status") == "approved"


_VERIFY_ERRORS = {
    60200: "parametre hatasi (numara bicimi)",
    60202: "bu dogrulama icin deneme sayisi doldu",
    60203: "bu numaraya cok fazla kod gonderildi",
    60205: "numara SMS alamaz (sabit hat)",
    60410: "Twilio bu numara icin gonderimi engelledi (dolandiricilik korumasi)",
    60605: "Turkiye Verify icin kapali (Verify > Settings > Geo permissions)",
}
