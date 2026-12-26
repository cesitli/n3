"""Urun ilanindan siparis (docs/Onayli-Ekranlar.md): satici acar, ilk kez gelen alici siparis verir, odeme ve iade."""
import re

import psycopg
from playwright.async_api import expect

from tests.ekran import isler
from tests.ekran.isler import ADMIN
from tests.onayli import onayli

IBAN = "TR33 0006 1005 1978 6457 8413 26"
SATIR = "Gülbahar Hatun Sokak No 7 Daire 3"


def _dogrula(iid: str) -> None:
    """Guven yoneticisinin onayi (yonetim ekrani test_seller_orders_db'de denenir)."""
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.sellers SET live = draft, draft = NULL, status = 'active'
                      WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s)""", (iid,))


async def _tasmiyor(p) -> None:
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "sayfa yana tasiyor"


@onayli("ilan-siparis", "siparis-odeme-iade")
async def test_ilandan_siparis_bastan_sona(sayfa, site):
    x = await isler.yayin_adimi(sayfa, urun=True, tutar=450)
    lid = await isler.yayinla(sayfa, x["id"])

    # Satici: bilgisini girer, siparisi acar
    p = await sayfa.open(f"/is/{x['id']}")
    kutu = p.locator("#siparis")
    await kutu.get_by_role("button", name="Satıcı bilgimi gir").click()
    d = p.get_by_role("dialog")
    await d.get_by_label("Unvan", exact=True).fill("Deneme Giyim Ltd. Şti.")
    await d.get_by_label("Vergi dairesi").fill("19 Mayıs")
    await d.get_by_label(re.compile("Vergi kimlik no")).fill("12345678901")
    await d.get_by_label("Telefon", exact=True).fill("0362 111 22 33")
    await d.get_by_label("Açık adres").fill("Deneme Mahallesi Örnek Sokak No 5")
    await d.get_by_label("Adres (il)").select_option("Samsun")
    await expect(d.get_by_label("Adres (ilçe)").locator("option", has_text="Atakum")).to_have_count(1)
    await d.get_by_label("Adres (ilçe)").first.select_option("Atakum")
    await d.get_by_label("IBAN (TR...)").fill(IBAN)
    await d.get_by_label(re.compile("Hesap sahibi")).fill("Deneme Giyim Ltd. Şti.")
    await d.get_by_role("checkbox").check()
    kaydet = d.get_by_role("button", name="Kaydet ve onaya gönder")
    await kaydet.click()
    await expect(d.locator(".err")).to_contain_text("T.C. kimlik")                # kimlik numarasi alinmaz
    await d.get_by_label(re.compile("Vergi kimlik no")).fill("1234567890")
    await _tasmiyor(p)
    await sayfa.shot("satici-bilgisi")
    await kaydet.click()
    await expect(d).to_have_count(0)
    await expect(kutu).to_contain_text("inceleniyor")
    await kutu.get_by_role("button", name="Siparişi aç").click()
    await kutu.get_by_label("Satılık adet").fill("2")
    await kutu.get_by_role("checkbox", name="Gelip alma").check()
    await kutu.get_by_role("checkbox", name="Kargo").check()
    await kutu.get_by_label("Kargo ücreti (TL)").fill("90")
    await _tasmiyor(p)
    await sayfa.shot("satici-ayar")
    await kutu.get_by_role("button", name="Siparişi aç").click()
    await expect(kutu).to_contain_text("henüz sipariş almıyor")                    # dogrulanana kadar kapali
    assert "order" not in (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]
    _dogrula(x["id"])

    # Ilk kez gelen alici
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    a = await ctx.new_page()
    a.on("pageerror", lambda e: sayfa.errors.append(f"betik hatasi: {e}"))
    a.on("response", lambda r: sayfa.errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
    await a.goto(f"{site}/is/{lid}", wait_until="networkidle")
    await expect(a.locator(".pr-seller")).to_contain_text("Deneme Giyim")
    form = a.locator("[data-block=order]")
    await expect(form).to_be_hidden()
    await a.locator(".pr-live .pr-opts .chip").first.click()                       # yukarida secilen forma hazir gelir
    ana = a.locator("#jobcard").get_by_role("button", name="Sipariş ver").locator("visible=true")
    await expect(ana).to_have_count(1)
    await ana.click()
    await expect(form).to_be_visible()
    if sayfa.size == "telefon":
        await expect(a.locator(".pr-bar")).to_be_hidden()
    grup = form.locator("[role=group][aria-label]").filter(has=a.locator(".chip"))
    await expect(grup.first.locator(".chip.on")).to_have_count(1)
    await form.get_by_role("button", name=re.compile("Kargo")).click()
    await form.get_by_label("Açık adres").fill(SATIR)
    await form.get_by_label("Adres (il)").select_option("Samsun")
    await expect(form.get_by_label("Adres (ilçe)").locator("option", has_text="Atakum")).to_have_count(1)
    await form.get_by_label("Adres (ilçe)").first.select_option("Atakum")
    await form.get_by_label("Adın", exact=True).fill("Ayşe Yılmaz")
    await form.get_by_label("Telefonun").fill("0532 111 22 33")
    # siparisten once: kim, adresi, toplam, teslim, cayma
    for t in ("Örnek Sokak", "0362 111 22 33", "540 TL", "14 gün", "İade kargosu"):
        await expect(form).to_contain_text(t)
    await expect(form).not_to_contain_text("TR33")
    await form.get_by_role("checkbox").last.check()
    gonder = form.get_by_role("button", name="Sipariş iste")
    for i in range(1, await grup.count()):
        await gonder.click()
        await expect(form.locator(".err")).to_contain_text("seç")                   # secenek eksikken gitmez
        await grup.nth(i).locator(".chip").first.click()
    await _tasmiyor(a)
    await form.scroll_into_view_if_needed()
    sahip, sayfa.page = sayfa.page, a
    await sayfa.shot("alici-form")
    await gonder.click()
    await a.locator("#notice-ok").check()
    await a.locator("#notice-go").click()
    await expect(a.get_by_text("Sipariş isteğin iletildi")).to_be_visible(timeout=15000)

    # Satici onaylar; IBAN ancak simdi alicida
    await a.goto(f"{site}/panelim", wait_until="networkidle")
    await expect(a.get_by_text("Onay bekliyor").first).to_be_visible()
    await expect(a.get_by_text("TR33")).to_have_count(0)
    p = sayfa.page = sahip
    p = await sayfa.open("/panelim")
    await p.get_by_text(re.compile("ilanında 1 sipariş isteği")).locator("xpath=..").get_by_role("link").click()
    row = p.locator("#siparis .bk-req").first
    await row.get_by_role("button", name="Onayla").click()
    await expect(p.locator("#siparis .bk-req").first).to_contain_text("Ödemesi bekleniyor")
    await p.locator("#siparis").scroll_into_view_if_needed()
    await p.wait_for_timeout(400)
    await sayfa.shot("satici-onayladi")
    await a.reload(wait_until="networkidle")
    await expect(a.locator(".ord-pay")).to_contain_text("TR33 0006")
    await expect(a.locator(".ord-pay")).to_contain_text("540 TL")
    await _tasmiyor(a)
    sayfa.page = a
    await a.locator(".ord-pay").scroll_into_view_if_needed()
    await sayfa.shot("alici-odeme")
    sayfa.page = sahip
    await p.locator("#siparis").get_by_role("button", name="Ödeme geldi").click()
    await expect(p.locator("#siparis .bk-req").first).to_contain_text("Ödemesi geldi")
    await p.locator("#siparis").get_by_role("button", name="Kargoya verdim").click()
    await p.locator("#siparis").get_by_label("Kargo firması").fill("Yurtiçi Kargo")
    await p.locator("#siparis").get_by_label("Takip numarası").fill("1234567890")
    await _tasmiyor(p)
    await sayfa.shot("satici-kargo")
    await p.locator("#siparis").get_by_role("button", name="Kaydet").click()
    await expect(p.locator("#siparis .bk-req").first).to_contain_text("Kargoda")
    await a.reload(wait_until="networkidle")
    await expect(a.get_by_text(re.compile("takip no 1234567890"))).to_be_visible()
    await expect(a.get_by_role("button", name="İptal et")).to_have_count(0)
    await p.locator("#siparis").get_by_role("button", name="Teslim edildi").click()
    await expect(p.locator("#siparis .bk-req").first).to_contain_text("Teslim edildi")

    # Alici cayar, satici iadeyi kapatir
    await a.reload(wait_until="networkidle")
    await expect(a.locator(".ord-pay")).to_have_count(0)
    await a.get_by_role("button", name="İade et").click()
    await a.get_by_role("button", name="Vazgeçtim, geri göndereceğim").click()
    await a.get_by_role("button", name="Satıcıya bildir").click()
    await expect(a.get_by_text(re.compile("Cayma bildirimin"))).to_be_visible()
    sayfa.page = a
    await sayfa.shot("alici-cayma")
    sayfa.page = sahip
    p = await sayfa.open(f"/is/{x['id']}")
    row = p.locator("#siparis .bk-req").first
    await expect(row).to_contain_text("caydı")
    await sayfa.shot("satici-iade")
    await row.get_by_role("button", name="İadeyi reddet").click()                  # gerekcesiyle reddeder, alici gorur
    await row.get_by_label(re.compile("Neden kabul etmiyorsun")).fill("Ürün giyilmiş ve yıkanmış")
    await row.get_by_role("button", name="Kaydet").click()
    row = p.locator("#siparis .bk-req").first
    await expect(row).to_contain_text("İade reddedildi")
    await a.reload(wait_until="networkidle")
    await expect(a.get_by_text(re.compile("giyilmiş"))).to_be_visible()
    await expect(a.get_by_role("link", name="bize yaz")).to_be_visible()
    await _tasmiyor(a)
    await row.get_by_role("button", name="Ürün geldi, parayı geri gönderdim").click()
    await expect(p.locator("#siparis .bk-req").first).to_contain_text("İade edildi")
    await a.reload(wait_until="networkidle")
    await expect(a.get_by_text("İade edildi").first).to_be_visible()
    await ctx.close()


async def test_siparis_kapaliyken_ilan_eskisi_gibi(sayfa, site):
    """Satici acmadikca urun ilani degismez: satici adsiz, dugme not kutusunu acar."""
    x = await isler.yayin_adimi(sayfa, urun=True)
    lid = await isler.yayinla(sayfa, x["id"])
    sayfa.api.cookies.clear()
    await sayfa.guest()
    p = await sayfa.open(f"/is/{lid}")
    await expect(p.locator("[data-block=order]")).to_have_count(0)
    await expect(p.locator(".pr-seller")).to_contain_text("burada görünmez")
    await p.locator("#jobcard").get_by_role("button", name="Satıcıya yaz").locator("visible=true").click()
    await expect(p.locator("[data-block=message] input[type=tel]")).to_be_visible()
