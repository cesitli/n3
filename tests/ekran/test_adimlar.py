"""Adimli is: ihtiyac yazilir, sistem adimlari cikarir ve kendi payini kendiliginden yapar, kisi kendi adimini isaretler, sonunda karsilandi mi diye sorulur."""
import re

from playwright.async_api import expect


async def _sigar(p):
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"), "Sayfa yana tasiyor"


async def _ac(sayfa):
    await sayfa.guest()
    r = (await sayfa.api.post("/v1/chat", json={"message": "Babam emekli oldu, evde çok sıkılıyor"})).json()
    p = await sayfa.open("/is/" + r["intent_id"])
    return r["intent_id"], p, p.locator(".stepc")


async def test_adimlar_kendiliginden_baslar_ve_ihtiyac_sorulur(sayfa):
    iid, p, kart = await _ac(sayfa)
    adim = kart.locator(".st")
    await expect(adim.nth(0)).to_have_class(re.compile("done"))          # sistemin payi: dugmeye basmadan yazildi
    await expect(adim.nth(0).locator(".st-out")).to_contain_text("Bahçe")
    await expect(adim.nth(0).get_by_role("button", name="Kopyala")).to_be_visible()
    await expect(adim.nth(2).get_by_role("button")).to_have_count(0)      # sirasi gelmeyen adimin dugmesi yok
    await _sigar(p)
    await sayfa.shot("adimlar")
    await adim.nth(1).get_by_role("button", name="Yaptım").click()
    await expect(adim.nth(1)).to_have_class(re.compile("done"))
    await adim.nth(2).get_by_role("button", name="Kendim hallettim").click()
    await expect(kart.get_by_text("İhtiyacın karşılandı mı?")).to_be_visible()
    await sayfa.shot("bitti")
    await kart.get_by_role("button", name=re.compile("^Evet")).click()
    await expect(p.locator(".donecard")).to_be_visible()
    await expect(p.locator("#add-form")).to_be_hidden()


async def test_sohbetten_adim_eklenir_ve_eksik_yazilir(sayfa):
    iid, p, kart = await _ac(sayfa)
    await expect(kart.locator(".st")).to_have_count(3)
    await expect(kart.locator(".st").first).to_have_class(re.compile("done"))
    await p.fill("#add-input", "Bir de yürüyüş grubu ekle")
    await p.press("#add-input", "Enter")
    await expect(kart.locator(".st")).to_have_count(4)
    await expect(p.locator("#thread .msg.ai").last).to_contain_text("yeniledim")
    await kart.locator(".st").nth(1).get_by_role("button", name="Yapamadım").click()
    await expect(kart.locator(".st.no")).to_have_count(1)
    await _sigar(p)


async def test_usta_yalniz_bir_adimdir(sayfa):
    iid, p, kart = await _ac(sayfa)
    await kart.locator(".st").nth(1).get_by_role("button", name="Yaptım").click()
    await kart.locator(".st").nth(2).locator(".btn.primary").click()
    await expect(p.locator(".flow-box")).to_be_visible()                 # o adimin isi pencerede acilir, bu is durur
    p = await sayfa.open("/is/" + iid)
    await expect(p.locator(".stepc").get_by_role("button", name=re.compile("^İşi aç"))).to_be_visible()


async def test_ana_ekranda_ihtiyac_cumleleri(sayfa):
    """Ana ekran tur ve islemden once ihtiyaci sorar; cumle kutuya yazilir, kisi gonderince adimli is baslar."""
    await sayfa.guest()
    p = await sayfa.open("/")
    kart = p.locator("#needs .need")
    await expect(kart.first).to_be_visible()
    once = await kart.all_inner_texts()
    await _sigar(p)
    await sayfa.shot("ihtiyac")
    await p.get_by_role("button", name="Başka örnekler").click()
    assert await kart.all_inner_texts() != once
    soz = await kart.first.inner_text()
    await kart.first.click()
    await expect(p.locator("#ask-input")).to_have_value(soz)
    await expect(p.locator("#eq")).to_be_visible()                       # denklem yerinde durur
