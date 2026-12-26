"""Tedarikci katalogu (116; Anayasa 13.19): baglanti sohbete yapistirilir, secimler tek kartta yapilir, urunler satilir,
siparis tedarikciye hazir bilgiyle iletilir."""
import re
from uuid import uuid4

from playwright.async_api import expect

from app.legal import company
from tests.ekran import tedarikci
from tests.ekran.test_ilan_siparis import _bilgiler, _dogrula, _tasmiyor, _ziyaretci
from tests.test_order_address_db import _q


async def _satici_bilgisi(p) -> None:
    d = p.get_by_role("dialog")
    await d.get_by_label("Unvan", exact=True).fill("Deneme Giyim Ltd. Şti.")
    await d.get_by_label("Vergi dairesi").fill("19 Mayıs")
    await d.get_by_label(re.compile("Vergi kimlik no")).fill(company()["vergi_no"])
    await d.get_by_label("Telefon", exact=True).fill("0362 111 22 33")
    await d.get_by_label("Açık adres").fill("Deneme Mahallesi Örnek Sokak No 5")
    await d.get_by_label("Adres (il)").select_option("Samsun")
    await expect(d.get_by_label("Adres (ilçe)").locator("option", has_text="Atakum")).to_have_count(1)
    await d.get_by_label("Adres (ilçe)").first.select_option("Atakum")
    await d.get_by_role("checkbox").check()
    await d.get_by_role("button", name="Kaydet ve onaya gönder").click()
    await expect(d).to_have_count(0)


async def test_katalog_baglanir_satilir_iletilir(sayfa, site):
    anahtar = "gizli" + uuid4().hex
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", f"tedarikçimin ürünleri https://bayi.ornek-tedarik.com/urun.xml?key={anahtar}")
    await p.locator("#ask-input").press("Enter")
    await expect(p.get_by_role("dialog").frame_locator("iframe").locator("#now .card")).to_contain_text(re.compile("ürün bağlantını", re.I), timeout=15000)
    assert anahtar not in await p.content()
    await sayfa.shot("baglanti")
    iid = str(_q("SELECT intent_id FROM core.supply_feeds ORDER BY created_at DESC LIMIT 1")[0][0])
    tedarikci.oku(iid)
    p = await sayfa.open(f"/is/{iid}")
    assert anahtar not in await p.content()
    kutu = p.locator(".supply")
    await expect(kutu).to_contain_text("5 ürün okundu")
    # kural yazarken ornek fiyatlar degisir
    ornek = kutu.locator(".sup-sample li").first
    once = await ornek.inner_text()
    await kutu.get_by_label("Kâr yüzdesi").fill("60")
    assert await ornek.inner_text() != once
    await kutu.get_by_role("button", name="Hepsini seç").click()
    await kutu.get_by_role("checkbox", name="Kargo").check()
    await kutu.get_by_label("Kargo ücreti (TL)").fill("90")
    await _tasmiyor(p)
    await sayfa.shot("secimler")
    await kutu.get_by_role("button", name="Satıcı bilgimi gir").scroll_into_view_if_needed()
    await sayfa.shot("secimler-alt")
    await kutu.get_by_role("button", name="Satıcı bilgimi gir").click()
    await _satici_bilgisi(p)
    await expect(kutu).to_contain_text("inceleniyor")
    await expect(kutu.get_by_role("button", name="5 ürünü yayınla")).to_be_disabled()
    _dogrula(iid)
    p = await sayfa.open(f"/is/{iid}")                                               # onaydan sonra secimler durur
    await expect(kutu.get_by_label("Kâr yüzdesi")).to_have_value("60")
    yayinla = kutu.get_by_role("button", name="5 ürünü yayınla")
    await yayinla.click()
    await expect(kutu.locator(".err")).to_contain_text("iznini onayla")
    await kutu.get_by_role("checkbox", name=re.compile("Bayilik sözleşmem")).check()
    await yayinla.click()
    await expect(kutu).to_contain_text(re.compile("hazırlanıyor|satışta"), timeout=15000)
    tedarikci.oku(iid)
    p = await sayfa.open(f"/is/{iid}")
    await expect(kutu).to_contain_text("4 ürün satışta")                             # biri az stoklu
    await kutu.locator("summary").click()
    await expect(kutu).to_contain_text("Stoğu az")
    await _tasmiyor(p)
    await sayfa.shot("yayinda")

    # Alici: urunu ilanindan alir
    lid = str(_q("SELECT id FROM core.nodes WHERE source = 'supply' AND status = 'active' AND attributes #>> '{supply,job}' = %s ORDER BY name LIMIT 1", iid)[0][0])
    _, a = await _ziyaretci(sayfa)
    await a.goto(f"{site}/is/{lid}", wait_until="networkidle")
    sahip, sayfa.page = sayfa.page, a
    await sayfa.shot("ilan")
    await a.locator("#jobcard").get_by_role("button", name="Satın al").locator("visible=true").click()
    al = a.locator("[data-block=order]")
    await expect(al.get_by_role("button", name=re.compile("TL öde"))).to_be_visible(timeout=15000)
    await _bilgiler(al)
    await al.get_by_role("checkbox").check()
    await al.get_by_role("button", name=re.compile("TL öde")).click()
    await a.locator("#notice-ok").check()
    await a.locator("#notice-go").click()
    await al.frame_locator("iframe").get_by_role("button", name="Ödendi").click(timeout=15000)
    await expect(al).to_contain_text("Satın alındı", timeout=15000)

    # Satici: siparis katalogun altinda; tedarikcinin paneline girilecek bilgi hazir
    sayfa.page = sahip
    p = await sayfa.open(f"/is/{iid}")
    sip = p.locator(".bk-req")
    await sip.get_by_role("button", name="Tedarikçiye ilet").click()
    await expect(sip).to_contain_text("Stok kodu")
    await expect(sip).to_contain_text("Ayşe Yılmaz")
    await _tasmiyor(p)
    await sayfa.shot("ilet")
    await sip.get_by_role("button", name="İlettim").click()
    await expect(sip).to_contain_text("Tedarikçiye ilettin")
    await expect(sip.get_by_role("button", name="Kargoya verdim")).to_be_visible()

    # Durdurunca urunler satistan kalkar
    await kutu.get_by_role("button", name="Satışı durdur").click()
    await expect(kutu).to_contain_text("durduruldu")
    assert _q("SELECT count(*) FROM core.nodes WHERE source = 'supply' AND status = 'active' AND attributes #>> '{supply,job}' = %s", iid)[0][0] == 0


async def test_cok_kategoride_sohbetle_secilir(sayfa):
    """Yuzlerce kategorili tedarikci: ne satacagini yazar, uyanlar kartta isaretlenir; yazdigi sayilar ve onceki secim durur."""
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", f"https://bayi.ornek-tedarik.com/urun.xml?key=gizli{uuid4().hex}")
    await p.locator("#ask-input").press("Enter")
    await expect(p.get_by_role("dialog").frame_locator("iframe").locator("#now .card")).to_contain_text(re.compile("ürün bağlantını", re.I), timeout=15000)
    iid = str(_q("SELECT intent_id FROM core.supply_feeds ORDER BY created_at DESC LIMIT 1")[0][0])
    asama = p.get_by_role("dialog").locator(".flow-now")
    await expect(asama).to_contain_text("1/3")
    tedarikci.oku(iid, cok=True)                                                     # dosya ekran açıkken okunur: aşama da ilerler
    await expect(p.get_by_role("dialog").frame_locator("iframe").locator(".supply")).to_contain_text("240 ürün okundu", timeout=20000)
    await expect(asama).to_contain_text("2/3")
    p = await sayfa.open(f"/is/{iid}")
    kutu, satir = p.locator(".supply"), p.locator(".supply .sup-cat")
    await expect(kutu).to_contain_text("240 ürün okundu")
    # her kategorinin sitedeki türü seçili gelir; liste değiştirmeye açıktır
    await expect(satir.filter(has_text="Mutfak çeşidi").first.locator("select option:checked")).to_have_text(re.compile("Mutfak"))
    assert await satir.first.locator("select option").count() > 20
    await _tasmiyor(p)
    await sayfa.shot("ilk")
    ilk = await satir.count()
    await kutu.get_by_role("button", name=re.compile("daha göster")).click()
    assert await satir.count() > ilk
    await kutu.get_by_role("group", name="Ana başlıklar").get_by_role("button", name=re.compile("Bahçe")).click()
    await expect(kutu).to_contain_text("40 kategoride 80 ürün seçili")
    await kutu.get_by_label("Sabit ekleme (TL)").fill("7")

    async def yaz(t: str) -> None:
        await p.fill("#add-input", t)
        await p.locator("#add-input").press("Enter")
    await yaz("mutfak çeşidi 3 ekle")
    await expect(p.locator("#thread")).to_contain_text("İşaretledim")
    await expect(kutu).to_contain_text("41 kategoride")
    await expect(kutu.get_by_label("Sabit ekleme (TL)")).to_have_value("7")
    await expect(p.locator("#thread .msg").last).to_be_in_viewport()
    await _tasmiyor(p)
    await sayfa.shot("sohbetle")
    await yaz("sadece oyuncakları sat")
    await expect(kutu).to_contain_text("40 kategoride 80 ürün seçili")
    await expect(satir.first).to_contain_text("Oyuncak")
    await yaz("kârı %55 yap")
    await expect(kutu.get_by_label("Kâr yüzdesi")).to_have_value("55")
    await kutu.get_by_role("button", name="Taslağı kaydet").click()
    await expect(kutu.get_by_role("button", name="Kaydedildi")).to_be_visible()
    c = _q("SELECT config FROM core.supply_feeds WHERE intent_id = %s", iid)[0][0]
    assert len(c["categories"]) == 40 and all("Oyuncak" in k for k in c["categories"]) and (c["rule"]["percent"], c["rule"]["add_try"]) == (55, 7)
