"""Isletme sayfasi (docs/Onayli-Ekranlar.md)."""
import re
from io import BytesIO

from PIL import Image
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


async def test_gorseller_adi_ve_aciklamasiyla_gorunur(sayfa, site):
    """Kapak, logo ve kalem gorseli: betiksiz sayfada (arama motoru) ve tarayicida ayni adres, ayni aciklama; dosya acilir."""
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    iid, pics = r.json()["intent_id"], {}
    buf = BytesIO()
    Image.new("RGB", (800, 600), (190, 120, 140)).save(buf, "JPEG")
    for kind in ("logo", "cover", "item"):
        r = await sayfa.api.post(f"/v1/jobs/{iid}/booking/image", params={"kind": kind}, content=buf.getvalue(),
                                 headers={"content-type": "image/jpeg"})
        assert r.status_code == 200, r.text
        pics[kind] = r.json()["id"]
    kalem = SETUP["services"][0]
    setup = {**SETUP, "logo": pics["logo"], "cover": pics["cover"], "services": [{**kalem, "photo": pics["item"]}, *SETUP["services"][1:]]}
    r = await sayfa.api.post(f"/v1/jobs/{iid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    adres = r.json()["url"]
    oku = "els => els.map(e => [e.getAttribute('src'), e.alt])"
    ctx = await sayfa.page.context.browser.new_context(java_script_enabled=False)
    duz = await ctx.new_page()
    await duz.goto(adres)
    betiksiz = await duz.locator("#ssr img").evaluate_all(oku)
    await ctx.close()
    p = await sayfa.open("/is/" + adres.rsplit("/is/", 1)[1])
    await expect(p.locator(".of-photo")).to_be_visible()
    cizilen = await p.locator("img.biz-cover, img.biz-logo, img.of-photo").evaluate_all(oku)
    assert len(cizilen) == 3 and sorted(cizilen) == sorted(betiksiz)
    for (src, alt), i in zip(cizilen, (pics["cover"], pics["logo"], pics["item"]), strict=True):
        assert src.endswith(f"-{i}.jpg") and SETUP["business_name"] in alt
    assert kalem["name"] in cizilen[2][1]
    await p.locator(".of-photo").scroll_into_view_if_needed()
    await expect(p.locator(".of-photo")).to_have_js_property("naturalWidth", 800)
