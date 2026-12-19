"""SMS saglayicilari ve OTP metni (veritabani gerekmez)."""
import json

import httpx
import pytest

from app.config import get_settings
from app.sms import SmsError
from app.sms.console import ConsoleSms


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("N3_NETGSM_USERCODE", "850xxx")
    monkeypatch.setenv("N3_NETGSM_PASSWORD", "sifre")
    monkeypatch.setenv("N3_NETGSM_MSGHEADER", "CESITLI")
    monkeypatch.setenv("N3_TWILIO_ACCOUNT_SID", "ACtest")
    monkeypatch.setenv("N3_TWILIO_AUTH_TOKEN", "tok")
    monkeypatch.setenv("N3_TWILIO_MESSAGING_SERVICE_SID", "MGtest")
    monkeypatch.setenv("N3_TWILIO_VERIFY_SERVICE_SID", "VAtest")
    monkeypatch.setenv("N3_PUBLIC_BASE_URL", "https://cesitliilanlar.com")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _netgsm(handler):
    from app.sms.netgsm import NetgsmSms
    p = NetgsmSms()
    p._client = httpx.AsyncClient(base_url="https://api.netgsm.com.tr", auth=("850xxx", "sifre"),
                                  transport=httpx.MockTransport(handler))
    return p


async def test_netgsm_sends_otp_body():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization", "")
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"code": "00", "jobid": "12345"})

    ref = await _netgsm(handler).send("+905321112233", "kod 123456")
    assert ref == "12345"
    assert seen["url"].endswith("/sms/rest/v2/otp")
    assert seen["auth"].startswith("Basic ")
    assert seen["body"] == {"msgheader": "CESITLI", "msg": "kod 123456", "no": "5321112233"}


@pytest.mark.parametrize("resp", [
    httpx.Response(200, json={"code": "41", "description": "header"}),
    httpx.Response(406, json={"code": "30"}),
    httpx.Response(200, text="oops"),
])
async def test_netgsm_errors_raise(resp):
    with pytest.raises(SmsError):
        await _netgsm(lambda req: resp).send("+905321112233", "x")


def _twilio(handler):
    from app.sms.twilio import TwilioSms
    p = TwilioSms()
    p._client = httpx.AsyncClient(base_url="https://api.twilio.com", auth=("ACtest", "tok"),
                                  transport=httpx.MockTransport(handler))
    return p


async def test_twilio_sends_form():
    seen = {}

    def handler(req: httpx.Request):
        from urllib.parse import parse_qs
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization", "")
        seen["body"] = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        return httpx.Response(201, json={"sid": "SM123", "status": "queued"})

    ref = await _twilio(handler).send("+905321112233", "kod 123456")
    assert ref == "SM123"
    assert seen["url"].endswith("/2010-04-01/Accounts/ACtest/Messages.json")
    assert seen["auth"].startswith("Basic ")
    assert seen["body"] == {"To": "+905321112233", "Body": "kod 123456", "MessagingServiceSid": "MGtest"}


@pytest.mark.parametrize("resp", [
    httpx.Response(400, json={"code": 21408, "message": "Permission", "status": 400}),
    httpx.Response(401, json={"code": 20003, "message": "Authenticate"}),
    httpx.Response(500, text="oops"),
])
async def test_twilio_errors_raise(resp):
    with pytest.raises(SmsError):
        await _twilio(lambda req: resp).send("+905321112233", "x")


async def test_twilio_requires_sender(monkeypatch):
    monkeypatch.setenv("N3_TWILIO_MESSAGING_SERVICE_SID", "")
    get_settings.cache_clear()
    from app.sms.twilio import TwilioSms
    with pytest.raises(RuntimeError):
        TwilioSms()


def _verify(handler):
    from app.sms.twilio import TwilioVerifySms
    p = TwilioVerifySms()
    p._client = httpx.AsyncClient(base_url="https://verify.twilio.com", auth=("ACtest", "tok"),
                                  transport=httpx.MockTransport(handler))
    return p


async def test_twilio_verify_send_and_check():
    from urllib.parse import parse_qs
    seen = []

    def handler(req: httpx.Request):
        body = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        seen.append((req.url.path, body))
        if req.url.path.endswith("/Verifications"):
            return httpx.Response(201, json={"sid": "VE1", "status": "pending"})
        if body["VerificationSid"] == "VEgone":
            return httpx.Response(404, json={"code": 20404, "message": "not found"})
        return httpx.Response(200, json={"status": "approved" if body["Code"] == "424242" else "pending"})

    p = _verify(handler)
    assert await p.send("+905321112233", "yok sayilir") == "VE1"
    assert seen[0] == ("/v2/Services/VAtest/Verifications", {"To": "+905321112233", "Channel": "sms", "Locale": "tr"})
    assert await p.check("VE1", "424242") is True
    assert seen[-1][1] == {"VerificationSid": "VE1", "Code": "424242"}
    assert await p.check("VE1", "000000") is False
    assert await p.check("VEgone", "424242") is None


async def test_twilio_verify_errors_raise():
    p = _verify(lambda req: httpx.Response(403, json={"code": 60605, "message": "geo"}))
    with pytest.raises(SmsError):
        await p.send("+905321112233", "x")
    with pytest.raises(SmsError):
        await p.check("VE1", "123456")


async def test_console_records():
    c = ConsoleSms()
    await c.send("+905321112233", "merhaba")
    assert c.sent[-1] == ("+905321112233", "merhaba")


def test_sms_text_ascii_and_webotp():
    from app.phone import sms_text
    t = sms_text("042917")
    assert t.isascii() and len(t) <= 160
    assert t.splitlines()[-1] == "@cesitliilanlar.com #042917"


def test_sms_enabled(monkeypatch):
    from app.sms import sms_enabled
    monkeypatch.setenv("N3_SMS_PROVIDER", "none")
    get_settings.cache_clear()
    assert not sms_enabled()
    monkeypatch.setenv("N3_SMS_PROVIDER", "console")
    get_settings.cache_clear()
    assert sms_enabled()
