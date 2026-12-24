"""Hesabi olan kisiden telefonu yeniden istenmez: metin yenilenince, oturum kapaninca, baska sekmede girince."""
import hashlib
import hmac
import secrets

import psycopg
from playwright.async_api import expect

from app.auth import hash_password
from tests.ekran import isler
from tests.ekran.conftest import NOTICE

SIFRE = "gizli-sifre-42"


async def _uye(e) -> str:
    """API oturumu dogrulanmis ve sifreli bir hesap olur. SMS yok: numara dogrudan veritabanina yazilir."""
    await e.guest()
    num = "05" + "".join(str(secrets.randbelow(10)) for _ in range(9))
    mac = hmac.new(b"t" * 64, ("+90" + num[1:]).encode(), hashlib.sha256).digest()     # conftest: N3_HMAC_KEY
    tok = hashlib.sha256(e.api.cookies["n3_oturum"].encode()).digest()
    with psycopg.connect(isler.ADMIN) as c:
        own = c.execute("SELECT owner_id FROM core.auth_tokens WHERE token_hash = %s", (tok,)).fetchone()[0]
        c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', %s, now())", (own, mac))
        c.execute("INSERT INTO core.credentials (owner_id, pw_hash) VALUES (%s, %s)", (own, hash_password(SIFRE)))
        c.execute("UPDATE core.nodes SET attributes = attributes || '{\"guest\": false}' WHERE id = %s", (own,))
    return num


def _oturumu_kapat(e) -> None:
    with psycopg.connect(isler.ADMIN) as c:
        c.execute("UPDATE core.auth_tokens SET revoked_at = now() WHERE token_hash = %s",
                  (hashlib.sha256(e.api.cookies["n3_oturum"].encode()).digest(),))


async def _uye_gorunur(p):
    await expect(p.locator(".idbtn")).to_be_attached()
    await expect(p.locator("#authbar")).to_be_hidden()


async def _gir(p, num):
    d = p.locator(".pv-box")
    await d.locator("input[type=tel]").fill(num)
    await d.locator("input[type=password]").fill(SIFRE)
    await d.get_by_role("button", name="Giriş yap").click()


async def test_metin_yenilenince_uye_kalir(sayfa):
    await _uye(sayfa)
    p = sayfa.page
    await p.context.add_init_script("if (!sessionStorage.getItem('bir')) { sessionStorage.setItem('bir', '1'); localStorage.removeItem('n3_notice') }")
    await sayfa.open("/")
    await p.locator("#notice-ok").check()
    await p.locator("#notice-go").click()
    await _uye_gorunur(p)
    await expect(p.locator(".pv-box")).to_have_count(0)


async def test_oturum_kapaninca_sifreyle_girilir(sayfa):
    num = await _uye(sayfa)
    p = await sayfa.open("/")
    await _uye_gorunur(p)
    _oturumu_kapat(sayfa)
    await p.reload(wait_until="networkidle")
    d = p.locator(".pv-box")
    await expect(d).to_have_count(1)
    await expect(d.locator("input[type=password]")).to_be_visible()     # SMS kodu degil, sifre
    await sayfa.shot("oturum-kapanmis")
    await _gir(p, num)
    await _uye_gorunur(p)
    await expect(d).to_have_count(0)


async def test_oturum_kapaninca_vazgecen_misafir_surer(sayfa):
    await _uye(sayfa)
    p = await sayfa.open("/")
    await _uye_gorunur(p)
    _oturumu_kapat(sayfa)
    await p.reload(wait_until="networkidle")
    await p.locator(".pv-box").get_by_role("button", name="Vazgeç").click()
    await expect(p.locator(".guestcard")).to_be_attached()
    await p.reload(wait_until="networkidle")
    await expect(p.locator(".guestcard")).to_be_attached()
    await expect(p.locator(".pv-box")).to_have_count(0)      # bir daha sorulmaz


async def test_yazarken_oturum_kapandiysa_is_hesapta_acilir(sayfa):
    num = await _uye(sayfa)
    p = await sayfa.open("/")
    await _uye_gorunur(p)
    _oturumu_kapat(sayfa)
    await p.fill("#ask-input", "Klimam soğutmuyor")
    await p.locator("#ask-input").press("Enter")
    await _gir(p, num)
    await expect(p.locator(".pv-box")).to_have_count(0)
    await expect(p.locator(".flow-box")).to_be_visible()
    await _uye_gorunur(p)
    r = await p.evaluate("() => fetch('/v1/jobs').then((r) => r.json())")
    assert len(r["jobs"]) == 1 and r["viewer"]["verified"] is True


async def test_baska_sekmede_dogrulanan_yeniden_sorulmaz(sayfa):
    await sayfa.guest()
    p = await sayfa.open("/")
    await expect(p.locator(".guestcard")).to_be_attached()
    await _uye(sayfa)                                         # ayni oturum baska sekmede dogrulandi
    await p.locator("#ab-signup").click()
    await _uye_gorunur(p)
    await expect(p.locator(".pv-box")).to_have_count(0)


async def test_kayit_penceresinden_sifreyle_girilir(sayfa):
    num = await _uye(sayfa)
    p = sayfa.page
    await p.context.clear_cookies()                           # baska cihaz: bu tarayicida hesap yok
    await p.context.add_init_script(f"localStorage.setItem('n3_notice', '{NOTICE}')")
    await sayfa.open("/")
    await p.locator("#ab-signup").click()
    await sayfa.shot("kayit-penceresi")
    await p.locator(".pv-box").get_by_role("button", name="Şifrenle gir").click()
    await _gir(p, num)
    await _uye_gorunur(p)
