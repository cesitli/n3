"""Kartla satin alma (docs/Onayli-Ekranlar.md): satici ilanini satisa acar; ilk kez gelen alici sohbete bir cumle yazip tek
karttan oder; siparis kendiliginden kesinlesir; kargo, teslim ve iade siparisin icinden yurur, para karta doner."""
import asyncio
import re

import psycopg
from playwright.async_api import expect

from app.legal import company
from tests.ekran import isler
from tests.ekran.isler import ADMIN
from tests.onayli import onayli

SATIR = "Gülbahar Hatun Sokak No 7 Daire 3"


def _dogrula(iid: str) -> None:
    """Guven yoneticisinin onayi (yonetim ekrani test_seller_orders_db'de denenir)."""
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.sellers SET live = draft, draft = NULL, status = 'active'
                      WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s)""", (iid,))


async def _tasmiyor(p) -> None:
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "sayfa yana tasiyor"


async def _satici(sayfa, x, p) -> None:
    """Satici bilgisini girer ve ilani satisa acar."""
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
    await expect(d.get_by_label(re.compile("IBAN"))).to_have_count(0)
    await d.get_by_role("checkbox").check()
    kaydet = d.get_by_role("button", name="Kaydet ve onaya gönder")
    await kaydet.click()
    await expect(d.locator(".err")).to_contain_text("T.C. kimlik")                # kimlik numarasi alinmaz
    await d.get_by_label(re.compile("Vergi kimlik no")).fill(company()["vergi_no"])
    await _tasmiyor(p)
    await sayfa.shot("satici-bilgisi")
    await kaydet.click()
    await expect(d).to_have_count(0)
    await expect(kutu).to_contain_text("inceleniyor")
    await kutu.get_by_role("button", name="Satışa aç").click()
    await kutu.get_by_label("Satılık adet").fill("2")
    await kutu.get_by_role("checkbox", name="Kargo").check()
    await kutu.get_by_label("Kargo ücreti (TL)").fill("90")
    await _tasmiyor(p)
    await sayfa.shot("satici-ayar")
    await kutu.get_by_role("button", name="Satışa aç").click()
    await expect(kutu).to_contain_text("henüz satışa açılmadı")                    # dogrulanana kadar kapali


async def _ziyaretci(sayfa):
    """Ilk kez gelen, aydinlatma metnini okumamis kisi."""
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size, reduced_motion="reduce")
    a = await ctx.new_page()
    a.on("pageerror", lambda e: sayfa.errors.append(f"betik hatasi: {e}"))
    a.on("response", lambda r: sayfa.errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
    return ctx, a


async def _bilgiler(kart) -> None:
    await kart.get_by_label("Açık adres").fill(SATIR)
    await kart.get_by_label("Adres (il)").select_option("Samsun")
    await expect(kart.get_by_label("Adres (ilçe)").locator("option", has_text="Atakum")).to_have_count(1)
    await kart.get_by_label("Adres (ilçe)").first.select_option("Atakum")
    await kart.get_by_label("Ad soyad").fill("Ayşe Yılmaz")
    await kart.get_by_label("Cep telefonu").fill("0532 111 22 33")
    await kart.get_by_label("E-posta").fill("alici@ornek.com")


@onayli("ilan-siparis", "siparis-odeme-iade")
async def test_sohbetten_satin_alma_bastan_sona(sayfa, site):
    x = await isler.yayin_adimi(sayfa, urun=True, tutar=450)
    lid = await isler.yayinla(sayfa, x["id"])
    p = await sayfa.open(f"/is/{x['id']}")
    await _satici(sayfa, x, p)
    assert "order" not in (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]
    _dogrula(x["id"])
    urun = (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]

    # Alici bir cumle yazar: urun, secenegi ve toplamiyla tek kartta gelir
    ctx, a = await _ziyaretci(sayfa)
    sahip, sayfa.page = sayfa.page, a
    await a.goto(site, wait_until="networkidle")
    secim = [o["values"][-1] for o in urun["order"]["options"]]                       # "Siyah M Kadın tişört istiyorum"
    await a.locator("#ask-input").fill(f"{' '.join(secim)} {urun['title']} istiyorum")
    await a.locator("#ask-input").press("Enter")
    await a.locator("#notice-go").click()
    satir = a.locator(".fd li").filter(has=a.locator(".buy, .fd-buy")).first
    await expect(satir).to_be_visible(timeout=15000)
    if await satir.locator(".fd-buy").count():                                       # birden cok urun uyuyorsa kisi secer (en yenisi once)
        await satir.locator(".fd-buy").click()
    kart = a.locator(".buy")
    ode = kart.get_by_role("button", name=re.compile(r"540 TL öde"))
    await expect(ode).to_be_visible(timeout=15000)
    await expect(kart.locator("[role=group][aria-label] .chip.on")).to_have_text(secim)            # cumledeki secenekler hazir
    for t in ("Örnek Sokak", "0362 111 22 33", "14 gün", "İade kargosu"):            # kim, teslim, cayma: odemeden once
        await expect(kart).to_contain_text(t)
    await _bilgiler(kart)
    await _tasmiyor(a)
    await kart.scroll_into_view_if_needed()
    await sayfa.shot("sohbette-kart")
    await ode.click()
    await expect(kart.locator(".err")).to_contain_text("kabul etmen")
    await kart.get_by_role("checkbox").check()
    await ode.click()
    form = kart.frame_locator("iframe")
    await expect(form.get_by_role("button", name="Ödendi")).to_be_visible(timeout=15000)          # kurulusun formu kartin icinde
    await _tasmiyor(a)
    await sayfa.shot("sohbette-odeme")
    await form.get_by_role("button", name="Ödeme başarısız").click()
    await expect(kart).to_contain_text("para alınmadı", timeout=15000)
    await expect(kart.get_by_label("Açık adres")).to_have_value(SATIR)               # yazdiklari durur
    await ode.click()
    await form.get_by_role("button", name="Ödendi").click()
    await expect(kart).to_contain_text("Satın alındı", timeout=15000)
    await _tasmiyor(a)
    await sayfa.shot("sohbette-alindi")

    # Satici: onay yok, odenmis siparis hazir gelir
    sayfa.page = sahip
    p = await sayfa.open("/panelim")
    await p.get_by_text(re.compile("ilanında 1 yeni sipariş")).locator("xpath=..").get_by_role("link").click()
    row = p.locator("#siparis .bk-req").first
    await expect(row).to_contain_text("Ödendi")
    await expect(row.get_by_role("button", name="Onayla")).to_have_count(0)
    await row.get_by_role("button", name="Teslimat adresini göster").click()
    await expect(row).to_contain_text(SATIR)
    await row.get_by_role("button", name="Kargoya verdim").click()
    await row.get_by_label("Kargo firması").fill("Yurtiçi Kargo")
    await row.get_by_label("Takip numarası").fill("1234567890")
    await row.scroll_into_view_if_needed()
    await _tasmiyor(p)
    await sayfa.shot("satici-kargo")
    await row.get_by_role("button", name="Kaydet").click()
    await expect(p.locator("#siparis .bk-req").first).to_contain_text("Kargoda")

    # Alici teslim alir, sonra cayar
    sayfa.page = a
    await a.goto(f"{site}/panelim", wait_until="networkidle")
    await expect(a.get_by_text(re.compile("takip no 1234567890"))).to_be_visible()
    await expect(a.get_by_role("button", name=re.compile("İptal et"))).to_have_count(0)
    await a.locator(".plink").filter(has_text="1234567890").get_by_role("button", name="Teslim aldım").click()
    await expect(a.locator(".plink").filter(has_text="1234567890")).to_contain_text("Teslim edildi")
    await a.get_by_role("button", name="İade et").click()
    await a.get_by_role("button", name="Vazgeçtim, geri göndereceğim").click()
    await a.get_by_role("button", name="Satıcıya bildir").click()
    await expect(a.get_by_text(re.compile("Cayma bildirimin"))).to_be_visible()
    await a.get_by_text(re.compile("Cayma bildirimin")).scroll_into_view_if_needed()
    await _tasmiyor(a)
    await sayfa.shot("alici-cayma")
    sayfa.page = sahip
    p = await sayfa.open(f"/is/{x['id']}")
    row = p.locator("#siparis .bk-req").first
    await expect(row).to_contain_text("caydı")
    await row.get_by_role("button", name="İadeyi reddet").click()                  # gerekcesiyle reddeder, alici gorur
    await row.get_by_label(re.compile("Neden kabul etmiyorsun")).fill("Ürün giyilmiş ve yıkanmış")
    await row.get_by_role("button", name="Kaydet").click()
    row = p.locator("#siparis .bk-req").first
    await expect(row).to_contain_text("İade reddedildi")
    await a.reload(wait_until="networkidle")
    await expect(a.get_by_text(re.compile("giyilmiş"))).to_be_visible()
    await expect(a.get_by_role("link", name="bize yaz")).to_be_visible()
    await _tasmiyor(a)
    await row.get_by_role("button", name="Ürün geldi, iadeyi tamamla").click()
    await expect(p.locator("#siparis .bk-req").first).to_contain_text("İade edildi")
    await p.locator("#siparis").scroll_into_view_if_needed()
    await sayfa.shot("satici-iade")
    await a.reload(wait_until="networkidle")
    await expect(a.get_by_text(re.compile("Para kartına dönüyor")).first).to_be_visible()
    sayfa.page = sahip
    await ctx.close()


@onayli("ilan-siparis")
async def test_ilandan_satin_alma_ve_iptal(sayfa, site):
    """Ilan sayfasindaki "Satin al" ayni karti acar; ikinci alista bilinenler sorulmaz; iptalde para karta doner."""
    x = await isler.yayin_adimi(sayfa, urun=True, tutar=450)
    lid = await isler.yayinla(sayfa, x["id"])
    await _satici(sayfa, x, await sayfa.open(f"/is/{x['id']}"))
    _dogrula(x["id"])
    ctx, a = await _ziyaretci(sayfa)
    sahip, sayfa.page = sayfa.page, a
    await a.goto(f"{site}/is/{lid}", wait_until="networkidle")
    await expect(a.locator(".pr-seller")).to_contain_text("Deneme Giyim")
    kart = a.locator("[data-block=order]")
    await expect(kart).to_be_hidden()
    await a.locator(".pr-live .pr-opts .chip").first.click()                       # yukarida secilen karta hazir gelir
    al = a.locator("#jobcard").get_by_role("button", name="Satın al").locator("visible=true")
    await expect(al).to_have_count(1)
    await al.click()
    ode = kart.get_by_role("button", name=re.compile(r"540 TL öde"))
    await expect(ode).to_be_visible(timeout=15000)
    if sayfa.size == "telefon":
        await expect(a.locator(".pr-bar")).to_be_hidden()
    grup = kart.locator("[role=group][aria-label]").filter(has=a.locator(".chip"))
    await expect(grup.first.locator(".chip.on")).to_have_count(1)
    await _bilgiler(kart)
    await kart.get_by_role("checkbox").check()
    for i in range(1, await grup.count()):
        await ode.click()
        await expect(kart.locator(".err")).to_contain_text("seç")                   # secenek eksikken gitmez
        await grup.nth(i).locator(".chip").first.click()
    await _tasmiyor(a)
    await kart.scroll_into_view_if_needed()
    await sayfa.shot("ilanda-kart")
    await ode.click()
    await a.locator("#notice-go").click()
    form = kart.frame_locator("iframe")
    await form.get_by_role("button", name="Ödendi").click(timeout=15000)
    await expect(kart).to_contain_text("Satın alındı", timeout=15000)
    await kart.get_by_role("link", name="Siparişlerim").click()
    await a.get_by_role("button", name=re.compile("İptal et")).click()
    await expect(a.get_by_text(re.compile("Para kartına dönüyor")).first).to_be_visible(timeout=15000)
    await _tasmiyor(a)
    await sayfa.shot("alici-iptal")
    await a.goto(f"{site}/is/{lid}", wait_until="networkidle")
    await al.click()
    await expect(kart).to_contain_text("Ayşe Yılmaz", timeout=15000)
    await expect(kart.get_by_label("Ad soyad")).to_have_count(0)
    sayfa.page = sahip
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
    await expect(p.locator("[data-block=message]").get_by_label("Not", exact=True)).to_be_visible()


async def test_dokunarak_alisveris_ve_iste_satin_al(sayfa, site):
    """Yazmadan: "Satıştaki ürünler" > tür > urunler > "Satın al". Is acan da onerisinde ayni dugmeyi ve saticinin adini gorur."""
    x = await isler.yayin_adimi(sayfa, urun=True, tutar=450)
    lid = await isler.yayinla(sayfa, x["id"])
    await _satici(sayfa, x, await sayfa.open(f"/is/{x['id']}"))
    _dogrula(x["id"])
    ad = (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]["title"]
    for _ in range(40):                                                            # raf arkada tazelenir
        d = (await sayfa.api.get("/v1/equation")).json()
        if tur := next((t["label"] for t in d.get("goods") or [] if t["key"] == x["tur"]), None):
            break
        await asyncio.sleep(0.3)
    ctx, a = await _ziyaretci(sayfa)
    sahip, sayfa.page = sayfa.page, a
    await a.goto(site, wait_until="networkidle")
    await a.locator("#notice-go").click()
    eq = a.locator("#eq")
    await expect(eq.locator(".eq-miss")).to_contain_text("İşlem")                  # dugme neden kapali yazar
    await eq.get_by_role("button", name="Satıştaki ürünler").click()
    await eq.get_by_role("button", name=tur, exact=True).click()
    git = eq.locator(".eq-go")
    await expect(git).to_have_text("Ürünleri göster")
    await expect(eq.locator(".eq-miss")).to_have_count(0)
    await _tasmiyor(a)
    await sayfa.shot("dokunarak-secim")
    await git.click()
    satir = a.locator(".fd li").filter(has_text=ad).first
    await expect(satir).to_be_visible(timeout=15000)
    if await satir.locator(".fd-buy").count():
        await satir.locator(".fd-buy").click()
    await expect(satir.locator(".buy .buy-go")).to_be_visible(timeout=15000)
    await expect(a.locator(".flow-box")).to_have_count(0)                          # is acilmadi
    await sayfa.shot("dokunarak-urunler")

    await a.get_by_role("button", name="Bu aramayla iş başlat").click()
    ic = a.frame_locator(".flow-box iframe")
    oneri = ic.locator(".sugg").filter(has_text=ad).filter(has=ic.locator(".fd-buy")).first
    await expect(oneri).to_contain_text("Satıcı: Deneme Giyim", timeout=20000)
    await expect(oneri.get_by_role("button", name="İlgileniyorum")).to_have_count(0)
    await oneri.scroll_into_view_if_needed()
    await sayfa.shot("iste-oneri")
    await oneri.locator(".fd-buy").click()
    await expect(ic.locator(".sugg .buy .buy-go")).to_be_visible(timeout=15000)          # ayni siparis karti, isin icinde
    sayfa.page = sahip
    await ctx.close()
