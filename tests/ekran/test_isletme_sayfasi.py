"""Isletme sayfasi (docs/Onayli-Ekranlar.md)."""
import re

from playwright.async_api import expect

from tests.onayli import onayli
from tests.test_booking_db import SETUP


async def _sayfa_kur(e) -> str:
    await e.guest()
    r = await e.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    assert r.status_code == 200, r.text
    r = await e.api.post(f"/v1/jobs/{r.json()['intent_id']}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return "/is/" + r.json()["url"].rsplit("/is/", 1)[1]


@onayli("sayfa-sahibi")
async def test_sahibi_sayfasini_musteri_gibi_gorur(sayfa):
    p = await sayfa.open(await _sayfa_kur(sayfa))
    await expect(p.locator(".jc-title")).to_have_text(SETUP["business_name"])
    assert await p.locator("#ssr").count() == 0
    await expect(p.get_by_text(re.compile("Sayfanı yönet"))).to_be_visible()
    await expect(p.locator(".calls button, .calls a").first).to_be_visible()


@onayli("sayfa-musteri")
async def test_musteri_onay_istenmeden_gorur_ve_kalemden_forma_gider(sayfa, site):
    adres = await _sayfa_kur(sayfa)
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    await p.goto(site + adres, wait_until="networkidle")
    await expect(p.locator("#notice")).to_be_hidden()
    assert await p.locator("#ssr").count() == 0
    await expect(p.locator(".calls button").first).to_be_visible()
    for s in SETUP["services"]:
        await expect(p.locator(".offerings li", has_text=s["name"]).first).to_be_visible()
    kalem = SETUP["services"][1]["name"]
    await p.locator(".offerings li", has_text=kalem).get_by_role("button").first.click()
    form = p.locator("[data-block=booking]")
    await expect(form).to_be_in_viewport()
    await expect(form.locator("[aria-pressed=true], .on, :checked").filter(has_text=kalem).first).to_be_visible()
    await ctx.close()


async def test_dis_klinigi_sahibi_cumlesiyle_sayfa_kurar(sayfa):
    """Klinik sahibinin cumlesi saglik bilgisi sayilmaz: riza karti yerine sayfa kurulumu acilir."""
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", "Diş kliniğim var, hastalarıma randevu vermek istiyorum")
    await p.keyboard.press("Enter")
    kurulum = p.locator("iframe").first.content_frame.locator("body")
    await expect(kurulum).to_contain_text(re.compile("Sayfa"), timeout=15000)
    await expect(p.get_by_text("özel nitelikli bilgi içeriyor")).to_have_count(0)
