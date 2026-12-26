"""Islemin icinden yazisma (115; Anayasa 13.14 i): alici siparisinden yazar, satici uyaridan tek dokunusla cevaplar."""
import re

from playwright.async_api import expect

from tests.ekran import isler
from tests.ekran.test_ilan_siparis import _bilgiler, _dogrula, _satici, _tasmiyor, _ziyaretci


async def _yaz(d, metin: str) -> None:
    await d.get_by_label("Mesaj", exact=True).fill(metin)
    await d.get_by_role("button", name="Gönder").click()
    await expect(d.locator(".rmsg.mine").last).to_contain_text(metin)
    await expect(d.get_by_label("Mesaj", exact=True)).to_have_value("")


async def test_siparisin_iki_tarafi_yazisir(sayfa, site):
    x = await isler.yayin_adimi(sayfa, urun=True, tutar=450)
    lid = await isler.yayinla(sayfa, x["id"])
    await _satici(sayfa, x, await sayfa.open(f"/is/{x['id']}"))
    _dogrula(x["id"])
    ctx, a = await _ziyaretci(sayfa)
    sahip, sayfa.page = sayfa.page, a
    await a.goto(f"{site}/is/{lid}", wait_until="networkidle")
    await a.locator("#jobcard").get_by_role("button", name="Satın al").locator("visible=true").click()
    kart = a.locator("[data-block=order]")
    grup = kart.locator("[role=group][aria-label]").filter(has=a.locator(".chip"))
    await expect(kart.get_by_role("button", name=re.compile("540 TL öde"))).to_be_visible(timeout=15000)
    for i in range(await grup.count()):
        await grup.nth(i).locator(".chip").first.click()
    await _bilgiler(kart)
    await kart.get_by_role("checkbox").check()
    await kart.get_by_role("button", name=re.compile("540 TL öde")).click()
    await a.locator("#notice-ok").check()                                            # ilk ziyaret: aydinlatma, sonra kaldigi yerden
    await a.locator("#notice-go").click()
    await kart.frame_locator("iframe").get_by_role("button", name="Ödendi").click(timeout=15000)
    await expect(kart).to_contain_text("Satın alındı", timeout=15000)

    # Alici: siparisinden yazar; kiminle ve ne hakkinda konustugu, siparisin adimlari gorunur
    await a.goto(f"{site}/panelim", wait_until="networkidle")
    await a.locator(".plink").filter(has_text="540 TL").get_by_role("button", name="Mesaj yaz").click()
    d = a.get_by_role("dialog")
    await expect(d).to_contain_text("Deneme Giyim")
    await expect(d).to_contain_text("ödendi")
    await d.get_by_role("button", name="Ne zaman kargoya verilir?").click()           # hazir cevap kutuya yazilir
    await d.get_by_role("button", name="Gönder").click()
    await expect(d.locator(".rmsg.mine")).to_contain_text("kargoya verilir")
    await _yaz(d, "Kapıcıya bırakabilirsiniz.")
    await _tasmiyor(a)
    await sayfa.shot("alici")
    await d.get_by_role("button", name="Kapat", exact=True).click()
    await expect(d).to_have_count(0)

    # Satici: panelindeki uyari konusmayi dogrudan acar
    sayfa.page = sahip
    p = await sayfa.open("/panelim")
    uyari = p.get_by_text(re.compile("Ayşe Yılmaz yazdı")).locator("xpath=..")
    await sayfa.shot("satici-uyari")
    await uyari.get_by_role("link", name="Cevapla").click()
    d = p.get_by_role("dialog")
    await expect(d.locator(".rmsg.theirs")).to_have_count(2)
    await expect(d).to_contain_text("540 TL")                                       # hangi siparis
    await _yaz(d, "Yarın kargoda.")
    await expect(d.get_by_label("Mesaj", exact=True)).to_be_in_viewport()
    await _tasmiyor(p)
    await sayfa.shot("satici")
    await d.get_by_role("button", name="Kapat", exact=True).click()
    await expect(p.get_by_text(re.compile("Ayşe Yılmaz yazdı"))).to_have_count(0)
    p = await sayfa.open(f"/is/{x['id']}")
    await expect(p.locator("#siparis .bk-req").first.get_by_role("button", name=re.compile("Mesaj yaz"))).to_be_visible()

    sayfa.page = a
    await a.reload(wait_until="networkidle")
    b = a.locator(".plink").filter(has_text="540 TL").get_by_role("button", name=re.compile("Mesaj yaz"))
    await expect(b.locator(".room-badge")).to_have_text("1")
    await b.click()
    await expect(a.get_by_role("dialog").locator(".rmsg.theirs")).to_contain_text("Yarın kargoda.")
    sayfa.page = sahip
    await ctx.close()
