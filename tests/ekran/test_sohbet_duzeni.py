"""Sohbetin duzeni her ekranda aynidir: mesajlar ustten baslar, yazma kutusu altta durur, alt bilgi konusmayi bolmez."""
from playwright.async_api import expect

OLCU = """(kutu) => { const r = document.querySelector(kutu).getBoundingClientRect(); const y = document.querySelector(kutu + " :is(textarea, input)").getBoundingClientRect();
  return {alt: innerHeight - r.bottom, yazi: y.width / r.width, boy: r.height}; }"""
GORUNUR = "x => { const r = x.getBoundingClientRect(); return r.top < innerHeight && r.bottom > 0; }"


async def _yaz(p, metin):
    n = await p.locator("#home-say .bubble.sys").count()
    await p.fill("#ask-input", metin)
    await p.keyboard.press("Enter")
    await expect(p.locator("#home-say .bubble.sys:not(.typing)")).to_have_count(n + 1)
    await p.wait_for_timeout(300)


async def _altta(p, kutu="#ask-form"):
    o = await p.evaluate(OLCU, kutu)
    assert 0 <= o["alt"] < 90, "yazma kutusu ekranin altinda degil"      # telefonda is ekraninda altinda pano seridi olabilir
    assert o["yazi"] > 0.55 and o["boy"] < 100, "yazi yeri dar: ornek metin satir satir kiriliyor"


async def test_konusma_ustten_baslar_kutu_altta_alt_bilgi_ekran_disinda(sayfa):
    await sayfa.guest()
    p = await sayfa.open("/")
    await _yaz(p, "merhaba")
    await _altta(p)
    ilk = await p.locator("#home-say > *").first.bounding_box()
    assert 40 < ilk["y"] < 200, "konusmanin ustunde bosluk var"
    alt_bilgi, turler = p.locator(".center > .site-foot"), p.locator("#home .eq-ssr")
    assert not await alt_bilgi.evaluate(GORUNUR) and not await turler.evaluate(GORUNUR)
    for _ in range(6):
        await _yaz(p, "merhaba")
    await _altta(p)
    assert await p.locator("#home-say .bubble.sys").last.evaluate(GORUNUR)
    assert not await alt_bilgi.evaluate(GORUNUR)
    son = await p.locator("#home-say > *").last.bounding_box()
    kutu = await p.locator("#ask-form").bounding_box()
    assert son["y"] + son["height"] <= kutu["y"], "yazma kutusu son mesaji ortuyor"
    # Yasal baglantilar silinmedi: kaydirinca altta
    await p.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    await expect(alt_bilgi.locator("a[href='/gizlilik-ve-kvkk']")).to_be_in_viewport()
    await expect(turler).to_be_attached()


async def test_panelde_ve_iste_kutu_ayni_yerde(sayfa):
    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    p = await sayfa.open(f"/is/{iid}")
    await expect(p.locator("#add-form .composer")).to_be_visible()
    await _altta(p, "#add-form .composer")
    p = await sayfa.open("/panelim")
    await expect(p.locator("#panel").get_by_text("Panelim").first).to_be_in_viewport()
    await _altta(p)
    await _yaz(p, "merhaba")
    await _altta(p)
    assert await p.locator("#home-say .bubble.sys").last.evaluate(GORUNUR), "yanit ekranda gorunmuyor"
    await expect(p.locator("#panel").get_by_text("Panelim").first).to_be_attached()      # panel yerinde, yukarida
    await sayfa.shot("panel")


async def test_gizlenen_sol_serit_sohbette_geri_acilir(sayfa):
    await sayfa.guest()
    p = await sayfa.open("/")
    if sayfa.size == "telefon":
        return      # telefonda serit menu dugmesiyle acilir
    await p.click("#rail-hide")
    await _yaz(p, "merhaba")
    await p.click("#rail-show")
    await expect(p.locator("#rail")).to_be_visible()
