"""Siparis ve teslimat adresi (docs/Onayli-Ekranlar.md): ilk kez gelen alici, sonra isletme."""
import re

import psycopg
from playwright.async_api import expect

from tests.ekran.isler import ADMIN
from tests.ekran.test_araclar import uye_yap
from tests.onayli import onayli
from tests.test_booking_db import SETUP

SATIR = "Gülbahar Hatun Sokak No 7 Daire 3"
KURULUM = {**SETUP, "capabilities": ["booking", "order"], "delivery": [{"kind": "pickup"}, {"kind": "cargo", "fee_try": 90}],
           "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}, {"name": "Şampuan", "price_try": 150, "stock": 5}]}


async def _sayfa_ac(sayfa) -> tuple[str, str]:
    await sayfa.guest()
    jid = (await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await sayfa.api.post(f"/v1/jobs/{jid}/booking", json={"setup": KURULUM, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return jid, r.json()["listing_id"]


@onayli("siparis-adres")
async def test_adres_kargoda_sorulur_ve_onaydan_sonra_gorunur(sayfa, site):
    jid, lid = await _sayfa_ac(sayfa)
    with psycopg.connect(ADMIN) as c:   # hangi teslim seklinin adres istedigi sozlukten
        ister = {k: (a["label"], a["address"]) for k, a in c.execute(
            "SELECT name, attributes FROM core.nodes WHERE kind = 'delivery_kind' AND owner_id IS NULL")}
    adressiz, adresli = ister["pickup"][0], ister["cargo"][0]
    assert ister["cargo"][1] and not ister["pickup"][1]

    # Ilk kez gelen alici: aydinlatma metnini okumamis
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    p.on("pageerror", lambda x: sayfa.errors.append(f"betik hatasi: {x}"))
    p.on("response", lambda r: sayfa.errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    form = p.locator("[data-block=order]")
    await form.get_by_role("button", name="Şampuan artır").click()
    adres = form.get_by_label("Açık adres")
    await expect(adres).to_be_hidden()                       # gelip alma: adres sorulmaz
    await form.get_by_role("button", name=re.compile(adresli)).click()
    await expect(adres).to_be_visible()
    await form.get_by_role("button", name=re.compile(adressiz)).click()
    await expect(adres).to_be_hidden()
    await form.get_by_role("button", name=re.compile(adresli)).click()
    await expect(form.get_by_text(re.compile("şifreli saklanır"))).to_be_visible()   # kime gittigi soruldugu yerde yazar
    await form.get_by_label("Adın").fill("Ayşe Yılmaz")
    await form.get_by_label("Telefonun").fill("0532 111 22 33")
    await form.get_by_role("checkbox").last.check()
    gonder = form.get_by_role("button", name="Sipariş iste")
    await gonder.click()
    await expect(form.get_by_text(re.compile("açık adresini"))).to_be_visible()      # eksikken gitmez
    await adres.fill(SATIR)
    await form.get_by_label("Adres (il)").select_option("Samsun")
    await expect(form.get_by_label("Adres (ilçe)").locator("option", has_text="Atakum")).to_have_count(1)
    await form.get_by_label("Adres (ilçe)").first.select_option("Atakum")
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "form yana tasiyor"
    await adres.scroll_into_view_if_needed()
    sahip, sayfa.page = sayfa.page, p
    await sayfa.shot("alici")
    sayfa.page = sahip
    await gonder.click()
    await p.locator("#notice-ok").check()                    # ilk islemde aydinlatma metni sorulur, siparis kaybolmaz
    await p.locator("#notice-go").click()
    await expect(p.get_by_text("Sipariş isteğin iletildi")).to_be_visible(timeout=15000)
    await ctx.close()

    # Isletme: onaydan once yalniz il ve ilce, sonra adresin tamami
    p = await sayfa.open(f"/is/{jid}")
    kutu = p.locator(".bk-req", has_text="Şampuan").first
    await expect(kutu).to_contain_text("Atakum / Samsun")
    await expect(kutu).to_contain_text("onayladıktan sonra")
    await expect(p.get_by_text(SATIR)).to_have_count(0)
    await kutu.get_by_role("button", name="Onayla").click()
    await p.locator(".bk-req", has_text="Şampuan").get_by_role("button", name="Teslimat adresini göster").click()
    await expect(p.get_by_text(re.compile(SATIR))).to_be_visible()
    await sayfa.shot("isletme")


async def test_kayitli_adres_dokunarak_secilir(sayfa):
    """Uyenin hesabindaki adres hazir gelir; siparisten sonra verdigi adresi Siparislerim'de gorur."""
    _, lid = await _sayfa_ac(sayfa)
    sayfa.api.cookies.clear()
    await sayfa.page.context.clear_cookies()
    await sayfa.guest()
    jid = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, jid)
    r = await sayfa.api.post("/v1/me/profile", json={"name": "Ayşe Yılmaz", "addresses": [
        {"label": "Ev", "line": SATIR, "city": "Samsun", "district": "Atakum"}]})
    assert r.status_code == 200, r.text
    p = await sayfa.open(f"/is/{lid}")
    form = p.locator("[data-block=order]")
    await form.get_by_role("button", name="Şampuan artır").click()
    await form.get_by_role("button", name=re.compile("Kargo")).click()
    await expect(form.get_by_role("button", name="Ev", exact=True)).to_have_attribute("aria-pressed", "true")
    await expect(form.get_by_text(re.compile(SATIR))).to_be_visible()
    await form.get_by_role("button", name="Başka adres").click()
    await expect(form.get_by_label("Açık adres")).to_be_visible()
    await form.get_by_role("button", name="Ev", exact=True).click()
    await form.get_by_label("Telefonun").fill("0532 111 22 33")
    await form.get_by_role("checkbox").last.check()
    await sayfa.shot("kayitli")
    await form.get_by_role("button", name="Sipariş iste").click()
    await expect(p.get_by_text("Sipariş isteğin iletildi")).to_be_visible()
    p = await sayfa.open("/panelim")
    await p.get_by_role("button", name="Verdiğim adres").click()
    await expect(p.get_by_text(re.compile(SATIR))).to_be_visible()
    await sayfa.shot("siparislerim")
