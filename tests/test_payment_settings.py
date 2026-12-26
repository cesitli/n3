"""Etkin odeme kurulusu ve sekilleri (app/payments/settings.py), odeme formundan donus sayfasi ve cerceve izni.
Veritabani gerekmez: yonetim ayarinin fonksiyonu sahte baglantiyla karsilanir."""
import httpx
import pytest

from app.config import get_settings
from app.main import app
from app.payments import settings


@pytest.fixture
def env(monkeypatch):
    def set_(**kw):
        for k in ("PSP", "PSP_TEST_MODE", "PAYTR_MERCHANT_ID", "PAYTR_MERCHANT_KEY", "PAYTR_MERCHANT_SALT",
                  "IYZICO_API_KEY", "IYZICO_SECRET_KEY", "IYZICO_BASE_URL"):
            monkeypatch.delenv("N3_" + k, raising=False)
        for k, v in kw.items():
            monkeypatch.setenv("N3_" + k, v)
        get_settings.cache_clear()
    yield set_
    get_settings.cache_clear()


PAYTR = {"PAYTR_MERCHANT_ID": "1", "PAYTR_MERCHANT_KEY": "k", "PAYTR_MERCHANT_SALT": "s"}
IYZI = {"IYZICO_API_KEY": "a", "IYZICO_SECRET_KEY": "b"}


def _v(paytr=None, iyzico=None, **kw):
    base = {"enabled": True, "test_mode": False, "methods": ["card"]}
    return {"primary": "paytr", "backup": "iyzico", "tester": False,
            "providers": {"paytr": {**base, **(paytr or {})}, "iyzico": {**base, **(iyzico or {})}}, **kw}


def _state(st):
    return {m["id"]: m["ready"] for m in st.methods()}


class Conn:
    """core.payment_settings() yerine: kurulu mu, ne donduruyor."""
    def __init__(self, exists, value=None):
        self.exists, self.value = exists, value

    async def execute(self, q, *a):
        row = {"ok": self.exists} if "to_regprocedure" in q else {"v": self.value}
        assert self.exists or "to_regprocedure" in q      # kurulu olmayan fonksiyon cagrilmaz

        class Cur:
            async def fetchone(self):
                return row
        return Cur()


def test_env_fallback(env):
    env()
    assert _state(settings.from_env()) == {"card": False, "eft": False}     # onay sureci: secilir ama odenmez
    env(PSP="paytr")
    assert _state(settings.from_env()) == {"card": False}                   # anahtar yok
    env(PSP="paytr", **PAYTR)
    st = settings.from_env()
    assert _state(st) == {"card": True} and not st.test_mode("paytr")       # havale/EFT ekrandan acilir
    env(PSP="paytr", PSP_TEST_MODE="true", **PAYTR)
    assert settings.from_env().ready and settings.from_env().test_mode("paytr")


async def test_load_order(env):
    env(PSP="paytr", **PAYTR)
    assert not (await settings.load(Conn(False))).approved
    assert not (await settings.load(Conn(True, None))).approved
    st = await settings.load(Conn(True, _v({"methods": ["card", "eft"]})))
    assert st.approved and _state(st) == {"card": True, "eft": True}
    env(PSP="off", **PAYTR)                      # onayli ayar varken .env kapatmaz
    assert (await settings.load(Conn(True, _v()))).ready
    env(PSP="fake", PSP_FAKE_SECRET="f" * 48)
    assert (await settings.load(Conn(True, _v()))).provider("card").name == "fake"


def test_primary_then_backup(env):
    env(**PAYTR, **IYZI)
    st = settings.from_json(_v({"methods": ["card", "eft"]}))
    assert st.provider("card").name == "paytr" and st.provider("eft").name == "paytr"
    assert settings.from_json(_v({"enabled": False})).provider("card").name == "iyzico"
    env(**IYZI)                                  # asil kurulusun anahtari yok: yedek alir, EFT onay bekler
    st = settings.from_json(_v({"methods": ["card", "eft"]}))
    assert st.provider("card").name == "iyzico" and _state(st) == {"card": True, "eft": False}
    # iyzico'nun adaptoru havale/EFT almaz: ayarda yazsa da acilmaz
    st = settings.from_json(_v({"enabled": False}, {"methods": ["card", "eft"]}))
    assert _state(st) == {"card": True}
    off = settings.from_json(_v({"enabled": False}, {"enabled": False}))
    assert off.methods() == [] and not off.ready


async def test_direct_transfer_needs_no_provider(env):
    """Dogrudan havale (074): kurulus kapali ya da anahtarsizken de odenir; acikken kurulusun EFT'sinin yerine gecer."""
    t = {"transfer": {"enabled": True, "iban": "TR330006100519786457841326"}}
    env()
    st = settings.from_json(_v({"enabled": False}, {"enabled": False}, **t))
    assert _state(st) == {"eft": True} and st.ready and st.provider("eft").name == "havale" and st.methods()[0]["direct"]
    env(**PAYTR)
    st = settings.from_json(_v({"methods": ["card", "eft"]}, **t))
    assert st.provider("card").name == "paytr" and st.provider("eft").name == "havale"
    off = settings.from_json(_v({"methods": ["card", "eft"]}, transfer={"enabled": False}))
    assert off.provider("eft").name == "paytr" and not off.methods()[1]["direct"]
    env()                                        # hesap yok, kurulus hazir degil: kurulus formu degil havale onizlemesi
    assert [(m["direct"], m["ready"]) for m in settings.from_env().methods()] == [(False, False), (True, False)]
    env(PSP="fake", PSP_FAKE_SECRET="f" * 48)
    st = await settings.load(Conn(True, _v(**t)))
    assert st.provider("card").name == "fake" and st.provider("eft").name == "havale"


def test_test_mode_only_for_admin(env):
    env(**PAYTR, **IYZI)
    t = _v({"test_mode": True}, {"enabled": False})
    assert not settings.from_json(t).ready                       # musteriye bedava kredi yolu acilmaz
    st = settings.from_json({**t, "tester": True})
    assert st.provider("card").test_mode and st.test_mode("paytr") and not st.test_mode("iyzico")
    # iyzico: ayardaki test modu adresle uyusmali
    only = dict(paytr={"enabled": False}, iyzico={"test_mode": True})
    assert not settings.from_json(_v(**only, tester=True)).ready
    env(**IYZI, IYZICO_BASE_URL="https://sandbox-api.iyzipay.com")
    assert settings.from_json(_v(**only, tester=True)).ready
    assert not settings.from_json(_v({"enabled": False})).ready  # canli denmis ama adres sandbox


async def test_return_page_and_frame_policy():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
        r = await c.get("/odeme-sonuc/N3ABCDEF0123")             # oturumsuz acilir
        csp = r.headers["content-security-policy"]
        assert r.status_code == 200 and "frame-ancestors 'self'" in csp and "script-src 'self'" in csp
        assert 'href="/kredim?odeme=N3ABCDEF0123"' in r.text
        assert (await c.get("/odeme-sonuc/a%22%3E%3Cb%3E1234")).status_code == 422
        k = (await c.get("/kredim")).headers["content-security-policy"]
        assert "frame-src 'self' https:" in k and "frame-ancestors 'none'" in k
        home = (await c.get("/")).headers["content-security-policy"]      # sohbetten satin almada form ana ekranda acilir (7.21)
        assert "frame-src 'self' https:" in home and "frame-ancestors 'self'" in home
        assert "frame-src" not in (await c.get("/iletisim")).headers["content-security-policy"]
