"""Sohbetin duzeni her ekranda aynidir: mesajlar ustten baslar, yazma kutusu altta durur, alt bilgi konusmayi bolmez."""
import os

import psycopg
from playwright.async_api import expect

ADMIN = os.environ.get("N3_TEST_ADMIN_URL")

OLCU = """(kutu) => { const r = document.querySelector(kutu).getBoundingClientRect(); const y = document.querySelector(kutu + " :is(textarea, input)").getBoundingClientRect();
  return {alt: innerHeight - r.bottom, yazi: y.width / r.width, boy: r.height, genis: innerWidth}; }"""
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
    assert o["yazi"] > 0.5 and o["boy"] < (80 if o["genis"] < 900 else 160), "yazi yeri dar: ornek metin satir satir kiriliyor"
    await _tek_cerceve(p, kutu)


async def _tek_cerceve(p, kutu):
    """Odaklaninca yalniz distaki kutu cercevelenir, dugmeler kutunun disina tasmaz."""
    yazi = p.locator(kutu).locator("textarea, input")
    await yazi.focus()
    c = await yazi.evaluate("x => { const s = getComputedStyle(x); return [s.borderTopWidth, s.boxShadow, s.outlineStyle]; }")
    assert c == ["0px", "none", "none"], f"kutunun icinde ikinci cerceve: {c}"
    assert await p.locator(kutu).evaluate("""k => { const r = k.getBoundingClientRect();
      return [...k.querySelectorAll("button, select, textarea, input")].filter((x) => x.offsetParent).every((x) => { const b = x.getBoundingClientRect(); return b.left >= r.left && b.right <= r.right; }); }"""), "dugme kutudan tasiyor"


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


async def test_kutuda_hangi_rolle_yazildigi_gorunur_ve_degisir(sayfa):
    """Birden cok rolu olan, bos ana ekranda kutudan rolunu secer; ekran o role gecer."""
    await sayfa.guest()
    for m in ("Evimi satmak istiyorum", "İşletmem için sayfa kurmak istiyorum"):
        assert (await sayfa.api.post("/v1/chat", json={"message": m, "new": True})).status_code == 200
    rol = next(j for j in (await sayfa.api.get("/v1/jobs")).json()["jobs"] if j["role_key"] != "personal")
    p = await sayfa.open("/")
    kutu = p.locator("#ask-role")
    await expect(kutu).to_be_visible()
    await _tek_cerceve(p, "#ask-form")
    await kutu.select_option(rol["role_key"])
    await expect(p.locator("#eq .eq-row").nth(1).locator(".chip.on")).to_have_text(rol["role"])
    assert f"rol={rol['role_key']}" in p.url
    await sayfa.shot("rol")


async def test_acik_her_iste_yazma_kutusu_var(sayfa):
    """Kendi ekrani olan isler (sayfa kurulumu, belge, plan) dahil: acik iste vekile hep yazilir."""
    await sayfa.guest()
    isler = [(await sayfa.api.post("/v1/roles/personal/page", json={})).json()["intent_id"]]
    for metin, asama in (("Bu akşam iş yemeği", "gathering"), ("Evimi boyatmak istiyorum", "doc_draft"), ("Halı yıkatmak istiyorum", "awaiting_quotes")):
        iid = (await sayfa.api.post("/v1/chat", json={"message": metin})).json()["intent_id"]
        with psycopg.connect(ADMIN, autocommit=True) as conn:
            conn.execute("UPDATE core.intents SET phase = %s WHERE id = %s", (asama, iid))
        isler.append(iid)
    for iid in isler:
        p = await sayfa.open("/is/" + iid)
        await expect(p.locator("#now > *:not(.typing)").first).to_be_visible()
        await expect(p.locator("#add-input")).to_be_visible()
        await _altta(p, "#add-form .composer")


async def test_sayfa_kurarken_sorulur_form_silinmez(sayfa):
    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/roles/personal/page", json={})).json()["intent_id"]
    p = await sayfa.open("/is/" + iid)
    ad = p.locator("#now input:visible").first
    await ad.fill("Deneme Salonu")
    soru = "Neden kapak görseli gerekir?"
    await p.fill("#add-input", soru)
    await p.press("#add-input", "Enter")
    await expect(p.locator("#thread .msg.ai").last).to_contain_text("kapak")
    await expect(ad).to_have_value("Deneme Salonu")          # kaydedilmemis form yerinde
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1")
    await sayfa.shot("sayfa_kurarken_soru")
    await p.reload()                                          # konusma o isin sohbetinde durur
    await expect(p.locator("#thread .msg.me", has_text=soru)).to_have_count(1)
    await expect(p.locator("#thread .msg.ai").last).to_contain_text("kapak")
