"""Sohbette soru (Sozlesmeler 1.11): cevap ekranda gorunur, is acilmaz; isin icinde sorulunca kart yerinde kalir."""
import re

from playwright.async_api import expect

from app import legal
from tests.ekran import isler


async def _sigar(p):
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"), "Sayfa yana tasiyor"


async def test_ilk_ziyaretci_site_sayfasini_sorar(sayfa):
    """Metni okumadan yazan kisi: okuyunca sorusu surer; cevap sayfanin kendi metnidir, dugmesi sayfayi acar."""
    p = await sayfa.open("/")
    await p.locator(".modal, dialog, [role=dialog]").get_by_role("button", name="Şimdi değil").click()
    await p.fill("#ask-input", legal.PAGES["hakkimizda"]["short"])
    await p.click("#ask-go")
    await p.check("#notice-ok")
    await p.click("#notice-go")
    cevap = p.locator("#home-say .bubble").last
    await expect(cevap).to_contain_text(re.compile(r".{80}", re.S))
    await expect(p.locator("#home-say .bubble.me").last).to_be_in_viewport()     # cevap basindan okunur
    git = p.locator("#home-say a[href='/hakkimizda']")
    await expect(git).to_be_visible()
    await expect(p.locator(".flow-box")).to_have_count(0)
    await _sigar(p)
    await sayfa.shot("cevap")
    await git.click()
    await p.wait_for_url("**/hakkimizda")


async def test_isin_icinde_soru_karti_bozmaz(sayfa):
    await sayfa.guest()
    r = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()
    p = await sayfa.open("/is/" + r["intent_id"])
    kart = p.locator("form.card").first
    await expect(kart).to_be_visible()
    for soru, dugme in (("Neden astar atılır?", None), ("iletişim", "/iletisim")):
        await p.fill("#add-input", soru)
        await p.press("#add-input", "Enter")
        await expect(p.locator("#thread .msg.ai").last).to_contain_text(re.compile("astar" if dugme is None else "@"))
        if dugme:
            await expect(p.locator(f"#thread a[href='{dugme}']")).to_be_visible()
        await expect(kart).to_be_visible()
    await _sigar(p)


async def test_sorulan_yerdeki_isletmeler_dokununca_acilir(sayfa):
    ad = "Soru Boya Evi"
    isler.isletme_ekle("Samsun", "İlkadım", ad, "+903620000077", "Deneme Sk. 1")
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", f"Samsun İlkadım {isler.rehber_turu().label} var mı?")
    await p.click("#ask-go")
    satir = p.locator("[data-guide] button", has_text=ad)
    await expect(satir).to_be_visible()
    await _sigar(p)
    await sayfa.shot("rehber")
    await satir.click()
    await expect(p.locator(".gw")).to_contain_text(ad)
