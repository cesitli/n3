"""Netgsm OTP hatti: POST https://api.netgsm.com.tr/sms/rest/v2/otp (Basic yetki, JSON).

OTP hatti oncelikli ve hizlidir; Turkce karakter kabul etmez, mesaj en cok 160 karakter, tek numara.
Yanit: {"code": "00", "jobid": "..."}; "00" disindaki kodlar hatadir (20 metin, 30 yetki/IP,
40-41 baslik, 50-52 numara, 60 OTP kredisi yok, 70 parametre, 100-101 sistem).
Gerekenler: Netgsm aboneligi, BTK onayli baslik (N3_NETGSM_MSGHEADER), OTP paketi ve
API kullanicisinin IP kisitina sunucu IP'si.
"""
from __future__ import annotations

import logging

import httpx

from app.config import get_settings
from app.sms.base import SmsError

log = logging.getLogger("n3.sms")

_ERRORS = {
    "20": "mesaj metni hatali veya cok uzun",
    "30": "kullanici/sifre hatali, API yetkisi yok ya da IP kisiti",
    "40": "baslik (gonderici adi) tanimli degil",
    "41": "baslik gecersiz",
    "50": "numara hatali", "51": "numara hatali", "52": "numara hatali",
    "60": "OTP kredisi yok",
    "70": "parametre hatasi",
    "100": "Netgsm sistem hatasi", "101": "Netgsm sistem hatasi",
}


class NetgsmSms:
    name = "netgsm"

    def __init__(self) -> None:
        s = get_settings()
        if not (s.netgsm_usercode and s.netgsm_password and s.netgsm_msgheader):
            raise RuntimeError("Netgsm icin N3_NETGSM_USERCODE, N3_NETGSM_PASSWORD, N3_NETGSM_MSGHEADER gerekli")
        self._header = s.netgsm_msgheader
        self._appname = s.netgsm_appname
        self._client = httpx.AsyncClient(base_url=s.netgsm_base_url, timeout=10.0,
                                         auth=(s.netgsm_usercode, s.netgsm_password))

    async def send(self, to_e164: str, text: str) -> str:
        if not to_e164.startswith("+90"):
            raise SmsError("yalniz +90")
        body = {"msgheader": self._header, "msg": text, "no": to_e164[3:]}  # 5XXXXXXXXX
        if self._appname:
            body["appname"] = self._appname
        try:
            r = await self._client.post("/sms/rest/v2/otp", json=body)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SmsError(f"netgsm baglanti/yanit hatasi: {type(e).__name__}") from e
        code = str(data.get("code", "")) if isinstance(data, dict) else ""
        if r.status_code >= 400 or code not in ("0", "00"):
            reason = _ERRORS.get(code, data.get("description") if isinstance(data, dict) else None)
            log.error("Netgsm OTP basarisiz: HTTP %s kod %s (%s)", r.status_code, code or "-", reason or "bilinmiyor")
            raise SmsError(f"netgsm kod {code or r.status_code}")
        return str(data.get("jobid") or "")
