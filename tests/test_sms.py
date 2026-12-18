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
