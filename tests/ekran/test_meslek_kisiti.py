"""Meslek kisitlari ekranda (106, docs/Onayli-Ekranlar.md): kisitli meslegin sahibi ve musterisi."""
import re

from playwright.async_api import expect

from tests.onayli import onayli
from tests.test_flow_db import _to_pick
from tests.test_limits_db import SETUP


@onayli("meslek-sayfasi")
async def test_avukat_fiyatsiz_sayfa_kurar_ve_sicil_numarasi_istenir(sayfa):
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Avukatım, sayfa açıp randevu vermek istiyorum"})
    p = await sayfa.open(f"/is/{r.json()['intent_id']}")
    form = p.locator(".bk-form")
    sicil = form.get_by_label("Baro sicil numarası")
    await expect(sicil).to_be_visible()
    await form.get_by_label("Sayfanın adı", exact=True).fill(SETUP["business_name"])
    await sicil.fill(SETUP["license_no"])
    await sayfa.shot("sayfa")
    konu = form.locator(".svc-row").first
    for _ in range(8):      # konularin oldugu adima kadar
        if await konu.is_visible():
            break
        await form.get_by_role("button", name=re.compile("^İleri")).click()
    await expect(konu).to_be_visible()
    if not await konu.locator("input[type=checkbox]").first.is_checked():
        await konu.locator("input[type=checkbox]").first.check()
    await sayfa.shot("konular")
    assert not await form.locator("input[placeholder*=Fiyat]:visible").count()
    await expect(form.get_by_text(re.compile("teklif", re.I)).locator("visible=true")).to_have_count(0)


@onayli("meslek-musteri")
async def test_avukat_arayan_teklif_degil_sayfa_ve_randevu_gorur(sayfa):
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Avukatım, sayfa açıp randevu vermek istiyorum"})
    r = await sayfa.api.post(f"/v1/jobs/{r.json()['intent_id']}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    adres = "/is/" + r.json()["url"].rsplit("/is/", 1)[1]
    p = await sayfa.open(adres)
    await expect(p.get_by_text(SETUP["license_no"])).to_be_visible()
    await expect(p.get_by_text("Fiyat sorulur")).to_have_count(0)
    await sayfa.shot("sayfa")

    sayfa.api.cookies.clear()
    await sayfa.page.context.clear_cookies()
    await sayfa.guest()
    iid = await _to_pick(sayfa.api, "Boşanma davası için usta bir avukat arıyorum")
    p = await sayfa.open(f"/is/{iid}")
    kart = p.locator("#now .sugg", has_text=SETUP["business_name"]).first
    await expect(kart.get_by_role("link", name="Randevu al")).to_be_visible()
    await expect(p.get_by_role("button", name=re.compile("yayınla", re.I)).locator("visible=true")).to_have_count(0)
    await expect(p.get_by_text(re.compile("teklif (iste|bağlantısı)", re.I)).locator("visible=true")).to_have_count(0)
