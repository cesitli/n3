"""Kisi islerini sohbetten bulur: yan panelde arama kutusu ve suzgec yoktur, "Ara" sohbete goturur."""
import re

from playwright.async_api import expect


async def _isler(sayfa):
    await sayfa.guest()
    out = []
    for m in ("Evimi boyatmak istiyorum", "Bu akşam iş yemeği"):
        out.append((await sayfa.api.post("/v1/chat", json={"message": m})).json()["intent_id"])
    return out


async def _ara(p):
    if (p.viewport_size or {})["width"] < 900:
        await p.click("#rail-toggle")
    await p.click("#rail-search")


async def _sigar(p):
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"), "Sayfa yana tasiyor"


async def test_yan_panelde_arama_kutusu_yok_isler_durur(sayfa):
    boya, yemek = await _isler(sayfa)
    p = await sayfa.open("/is/" + boya)
    await expect(p.locator("form.card").first).to_be_visible()
    assert await p.locator("#board input").count() == 0
    for x in (boya, yemek):
        await expect(p.locator(f"#board-jobs a[href='/is/{x}']")).to_have_count(1)


async def test_ara_sohbette_sorar_secince_isler_sohbette_siralanir(sayfa):
    boya, yemek = await _isler(sayfa)
    p = await sayfa.open("/")
    await expect(p.locator(f"#rail-list a[href='/is/{boya}']")).to_have_count(1)
    await _ara(p)
    secenek = p.locator("#home-say .chips button")
    await expect(secenek.first).to_be_in_viewport()
    await _sigar(p)
    await sayfa.shot("ara")
    await secenek.filter(has_text=re.compile("bekleyen", re.I)).click()
    for x in (boya, yemek):
        await expect(p.locator(f"#home-say a[href='/is/{x}']")).to_be_visible()
    await expect(p.locator("#home-say [data-find]")).to_have_count(0)
    await p.fill("#ask-input", "boya işimi bul")
    await p.keyboard.press("Enter")
    await expect(p.locator(f"#home-say a[href='/is/{boya}']")).to_have_count(2)
    await expect(p.locator(f"#home-say a[href='/is/{yemek}']")).to_have_count(1)
    await expect(p.locator(".flow-box")).to_have_count(0)      # is acilmaz
    await _sigar(p)
    await sayfa.shot("bulundu")


async def test_isin_icinden_sorulur_kart_yerinde_kalir(sayfa):
    boya, yemek = await _isler(sayfa)
    p = await sayfa.open("/is/" + yemek)
    kart = p.locator("form.card").first
    await expect(kart).to_be_visible()
    await _ara(p)
    await expect(p.locator("#thread .chips[data-find] button").first).to_be_in_viewport()
    await p.fill("#add-input", "boya işimi göster")
    await p.press("#add-input", "Enter")
    bag = p.locator(f"#thread a[href='/is/{boya}']")
    await expect(bag).to_be_visible()
    await expect(kart).to_be_visible()
    await _sigar(p)
    await sayfa.shot("is_icinden")
    await bag.click()
    await p.wait_for_url("**/is/" + boya)
