"""Tedarikci katalogu (116): baglanti sohbete yapistirilir, secimler tek kartta yapilir, urunler satilir,
siparis tedarikciye hazir bilgiyle iletilir."""
import asyncio
import re
from uuid import uuid4

from playwright.async_api import expect

from app.legal import company
from tests.ekran import tedarikci
from tests.sahte_hizmet import BAYI, KARGO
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
    await a.locator("#notice-go").click()
    await al.frame_locator("iframe").get_by_role("button", name="Ödendi").click(timeout=15000)
    await expect(al).to_contain_text("Satın alındı", timeout=15000)

    # Yalniz ne almak istedigini yazan alici once satistaki urunu gorur; aradigi yoksa ayni yerden is baslatir
    await a.goto(site, wait_until="networkidle")
    await a.locator("#ask-input").fill("saklama kabı almak istiyorum")
    await a.locator("#ask-input").press("Enter")
    liste = a.locator(".fd")
    await expect(liste.locator("li").first).to_contain_text("Cam saklama kabı", timeout=15000)
    await expect(liste.locator(".buy, .fd-buy").first).to_be_visible(timeout=15000)
    await _tasmiyor(a)
    await sayfa.shot("almak-istiyorum")
    await liste.get_by_role("button", name="Bu aramayla iş başlat").click()
    await expect(a.get_by_role("dialog").frame_locator("iframe").locator("#now .card").first).to_be_visible(timeout=15000)

    # Ikinci alici ayni urunu alir: onun siparisi asagida siteden iletilir
    _, a = await _ziyaretci(sayfa)
    await a.goto(f"{site}/is/{lid}", wait_until="networkidle")
    await a.locator("#jobcard").get_by_role("button", name="Satın al").locator("visible=true").click()
    al = a.locator("[data-block=order]")
    await expect(al.get_by_role("button", name=re.compile("TL öde"))).to_be_visible(timeout=15000)
    await _bilgiler(al)
    await al.get_by_role("checkbox").check()
    await al.get_by_role("button", name=re.compile("TL öde")).click()
    await a.locator("#notice-go").click()
    await al.frame_locator("iframe").get_by_role("button", name="Ödendi").click(timeout=15000)
    await expect(al).to_contain_text("Satın alındı", timeout=15000)

    # Satici: siparis katalogun altinda; tedarikcinin paneline girilecek bilgi hazir
    sayfa.page = sahip
    p = await sayfa.open(f"/is/{iid}")
    sip, oteki = p.locator(".bk-req").first, p.locator(".bk-req").nth(1)
    await sip.get_by_role("button", name="Tedarikçiye ilet").click()
    await expect(sip).to_contain_text("Stok kodu")
    await expect(sip).to_contain_text("Ayşe Yılmaz")
    await _tasmiyor(p)
    await sayfa.shot("ilet")
    await sip.get_by_role("button", name="İlettim").click()
    await expect(sip).to_contain_text("Tedarikçiye ilettin")
    await expect(sip.get_by_role("button", name="Kargoya verdim")).to_be_visible()

    # Hesaplar baglanir: odenmis siparis tutariyla gelir, tek onayla tedarikciye gecer
    await kutu.get_by_role("button", name="Hesabımı bağla").scroll_into_view_if_needed()
    await sayfa.shot("hesap-daveti")
    await kutu.get_by_role("button", name="Hesabımı bağla").click()
    await kutu.get_by_label("Akıllı Bayi anahtarı").fill("yanlis-anahtar")
    await kutu.get_by_label("Basit Kargo anahtarı").fill(KARGO)
    await kutu.get_by_role("button", name="Bağla ve dene").click()
    await expect(kutu.locator(".err")).to_contain_text("anahtarı geçersiz")
    await kutu.get_by_label("Akıllı Bayi anahtarı").fill(BAYI)
    await _tasmiyor(p)
    await sayfa.shot("hesap-bagla")
    await kutu.get_by_role("button", name="Bağla ve dene").click()
    await expect(kutu).to_contain_text("Siparişler siteden iletiliyor")
    await expect(oteki).to_be_visible()
    sip = oteki                                                                      # elle iletilen siparis siraya girmez
    onay = sip.get_by_role("button", name=re.compile("Onayla ve ilet"))
    await expect(onay).to_be_visible(timeout=15000)
    await expect(sip).to_contain_text(re.compile("Sana kalan|Zararın"))
    assert BAYI not in await p.content() and KARGO not in await p.content()
    await _tasmiyor(p)
    await sip.scroll_into_view_if_needed()
    await sayfa.shot("onay")
    await sip.get_by_text("Desi farklı").click()                                      # dosyada desi yok: siparişte düzeltilir
    await sip.get_by_label("Bir adedin desisi").fill("3")
    await _tasmiyor(p)
    await sayfa.shot("desi")
    await sip.get_by_role("button", name="Yeniden hesapla").click()
    await expect(sip).to_contain_text("3 desi", timeout=15000)
    await onay.click()
    await expect(sip).to_contain_text(re.compile(r"Tedarikçideki sipariş numarası 6102\d{4}"), timeout=15000)
    await expect(sip).to_contain_text("Tedarikçiye ilettin")
    await _tasmiyor(p)
    await sayfa.shot("iletildi")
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
    await p.evaluate("scrollTo(0, document.querySelector('#now').offsetTop - 120)")     # kartın başındayken yazar: yanıt gelince sayfa sona kaçmaz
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
    await yaz("mutfak çeşidi 3 %40")                                                  # oran yalniz o kategorinin
    await expect(satir.filter(has_text="Mutfak çeşidi 3 ").first.get_by_label("kendi kâr oranı")).to_have_value("40")
    await expect(kutu).to_contain_text("41 kategoride")
    await expect(kutu.get_by_label("Kâr yüzdesi")).to_have_value("55")
    await _tasmiyor(p)
    await sayfa.shot("kendi-orani")
    await p.goto(p.url.split("/is/")[0] + f"/?islem={iid}", wait_until="networkidle")
    ic = p.get_by_role("dialog").frame_locator("iframe")
    await ic.locator("#add-input").fill("pencereyi kapat")
    await ic.locator("#add-input").press("Enter")
    await expect(p.get_by_role("dialog")).to_have_count(0)
    assert _q("SELECT count(*) FROM core.intents WHERE parent_intent_id = %s", iid)[0][0] == 0


async def test_ayni_urun_iki_tedarikcide_tek_ilan(sayfa):
    """13.19 k: ikinci tedarikcideki ayni urun sorulur; onaylaninca sitede tek urun kalir, altinda tedarikcileri yazar."""
    from tests.test_seller_orders_db import SATICI

    await sayfa.guest()

    async def yayinla(url: str) -> str:
        iid = (await sayfa.api.post("/v1/chat", json={"message": f"{url}?key=gizli{uuid4().hex}"})).json()["intent_id"]
        tedarikci.oku(iid)
        if not _q("SELECT 1 FROM core.sellers s JOIN core.intents i ON i.owner_id = s.owner_id WHERE i.id = %s AND s.status = 'active'", iid):
            assert (await sayfa.api.post("/v1/me/seller", json=SATICI)).status_code == 200
            _dogrula(iid)
        v = (await sayfa.api.get(f"/v1/jobs/{iid}/supply")).json()
        r = await sayfa.api.post(f"/v1/jobs/{iid}/supply", json={"categories": {c["name"]: c["type"] for c in v["categories"]}, "rule": {"percent": 40, "round_to": 5},
                                                                 "ship_days": 3, "delivery": [{"kind": "cargo", "fee_try": 90}], "publish": True, "consent": True})
        assert r.status_code == 200, r.text
        tedarikci.oku(iid)
        return iid
    bir = await yayinla("https://bayi.ornek-tedarik.com/urun.xml")
    iki = await yayinla("https://oteki-toptan.com/urun.xml")
    p = await sayfa.open(f"/is/{iki}")
    kutu = p.locator(".supply")
    await expect(kutu).to_contain_text("2 ürün başka tedarikçindeki ürünle aynı olabilir")
    await expect(kutu).to_contain_text("1 ürün satışta")
    await expect(kutu.locator(".sup-twin")).to_have_count(2)
    await expect(kutu.locator(".sup-twin").first).to_contain_text("resmi de aynı")
    await expect(kutu.get_by_role("checkbox").first).to_be_checked()
    await _tasmiyor(p)
    await sayfa.shot("ayni-mi")
    await kutu.get_by_role("checkbox").nth(1).uncheck()
    async with p.expect_response(lambda r: r.url.endswith("/supply/same")):      # onay yazilmadan okunursa eski kararla okunur
        await kutu.get_by_role("button", name="Onayla").click()
    tedarikci.oku(iki)
    p = await sayfa.open(f"/is/{iki}")
    await expect(kutu).to_contain_text("tek ilan")
    await expect(kutu).to_contain_text("3 ürün satışta")
    await expect(kutu.locator(".sup-twin")).to_have_count(0)
    await kutu.locator("summary", has_text="tek ilan").click()
    await sayfa.shot("tek-ilan")
    assert _q("SELECT count(*) FROM core.supply_sources a JOIN core.supply_sources b USING (listing_id) JOIN core.supply_feeds f ON f.id = a.feed_id WHERE f.intent_id = %s AND a.feed_id <> b.feed_id", bir)[0][0] == 1
    lid = _q("SELECT s.listing_id FROM core.supply_sources s GROUP BY 1 HAVING count(*) > 1 ORDER BY 1 DESC LIMIT 1")[0][0]
    p = await sayfa.open(f"/is/{lid}")
    await expect(p.locator("body")).to_contain_text("yalnız sen görürsün")
    await expect(p.locator("body")).to_contain_text("oteki-toptan.com")
    await _tasmiyor(p)
    await sayfa.shot("tedarikcileri")


async def test_zarar_uyarisi_ve_ozgun_metin_onayi(sayfa, site):
    """13.19 c, l: gider yazilinca zarar eden urunler sayisiyla gorunur ve onay bekler; butun urunlerin metni orneklere bakilip bir kez onaylanir."""
    from tests.test_seller_orders_db import SATICI

    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/chat", json={"message": f"https://bayi.ornek-tedarik.com/urun.xml?key=gizli{uuid4().hex}"})).json()["intent_id"]
    tedarikci.oku(iid)
    assert (await sayfa.api.post("/v1/me/seller", json=SATICI)).status_code == 200
    _dogrula(iid)
    p = await sayfa.open(f"/is/{iid}")
    kutu = p.locator(".supply")
    await kutu.get_by_role("button", name="Hepsini seç").click()
    await kutu.get_by_role("checkbox", name="Kargo").check()
    await kutu.get_by_label("Kargo ücreti (TL)").fill("50")
    await expect(kutu).not_to_contain_text("zarar ediyor")
    await kutu.get_by_label("Sipariş başına kargo giderin").fill("100")
    await kutu.get_by_label("Ödeme komisyonu").fill("4.5")
    await expect(kutu).to_contain_text(re.compile("[0-9]+ ürün zarar ediyor"), timeout=10000)
    await expect(kutu.locator(".sup-sample")).to_contain_text("giderler düşünce")
    await kutu.get_by_label("Ödeme komisyonu").scroll_into_view_if_needed()
    await _tasmiyor(p)
    await sayfa.shot("gider")
    await kutu.get_by_role("checkbox", name=re.compile("Bayilik sözleşmem")).check()
    await kutu.get_by_role("button", name="5 ürünü yayınla").click()
    await expect(kutu).to_contain_text(re.compile("hazırlanıyor|satışta"), timeout=15000)
    tedarikci.oku(iid)
    p = await sayfa.open(f"/is/{iid}")
    await expect(kutu).to_contain_text("zarar edeceği için yayında değil")
    aktif = lambda: _q("SELECT count(*) FROM core.nodes WHERE source = 'supply' AND status = 'active' AND attributes #>> '{supply,job}' = %s", iid)[0][0]  # noqa: E731
    once = aktif()
    assert once < 4
    await _tasmiyor(p)
    await sayfa.shot("zarar")
    await kutu.get_by_role("button", name="Zararına da olsa yayınla").click()
    await expect(kutu.get_by_role("button", name="Zararına da olsa yayınla")).to_have_count(0, timeout=15000)
    tedarikci.oku(iid)
    assert aktif() == 4

    metin = "{} için yazılmış deneme metnidir. Ürünün neye yaradığını, nasıl kullanıldığını ve hangi ölçüde olduğunu alıcının anlayacağı sade sözcüklerle anlatır; bilgiler tedarikçinin dosyasından alınmıştır."
    for n, (lid, ad) in enumerate(_q("SELECT id, name FROM core.nodes WHERE source = 'supply' AND status = 'active' AND attributes #>> '{supply,job}' = %s ORDER BY name", iid)):
        _q("INSERT INTO core.supply_texts (listing_id, feed_id, src, state, body) SELECT %s, id, 'x', %s, %s FROM core.supply_feeds WHERE intent_id = %s RETURNING 1",
           lid, ["ready", "ready", "alike", "short"][n], None if n == 3 else metin.format(ad), iid)
    p = await sayfa.open(f"/is/{iid}")
    await expect(kutu).to_contain_text("3 ürünün özgün metni hazır")
    await expect(p.locator("#board-info .jc-status")).to_contain_text("özgün metin")
    ornek = kutu.locator(".sup-text")
    await expect(ornek).to_have_count(3)
    await _tasmiyor(p)
    await sayfa.shot("metin")
    await ornek.filter(has_text="Google'a açılmaz").get_by_role("button", name="Bunu kullanma").click()
    await kutu.get_by_role("button", name="2 metni onayla").click()
    await expect(kutu).to_contain_text(re.compile("2 ürün özgün metniyle satışta, 2 tanesi Google"), timeout=15000)
    await expect(p.locator("#board-info .jc-status")).not_to_contain_text("özgün metin")   # sag bolum de sayfa yenilenmeden degisir
    tedarikci.oku(iid)
    lid = _q("SELECT listing_id FROM core.supply_texts t JOIN core.supply_feeds f ON f.id = t.feed_id WHERE f.intent_id = %s AND t.state = 'ready' LIMIT 1", iid)[0][0]
    p = await sayfa.open(f"/is/{lid}")
    await expect(p.locator("body")).to_contain_text("deneme metnidir")


async def test_urunlerim_ve_ikinci_kez_yapistirilan_baglanti(sayfa):
    """ "ürünlerim" kendi urunlerini gosterir; ayni baglanti yeniden yapistirilinca yayindaki katalog acilir, ikinci is kalmaz."""
    baglanti = f"https://bayi.ornek-tedarik.com/urun.xml?key=gizli{uuid4().hex}"
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", f"tedarikçimin ürünleri {baglanti}")
    await p.locator("#ask-input").press("Enter")
    kart = p.get_by_role("dialog").frame_locator("iframe")
    await expect(kart.locator("#now .card")).to_contain_text(re.compile("ürün bağlantını", re.I), timeout=15000)
    iid, sahip = (str(x) for x in _q("SELECT intent_id, owner_id FROM core.supply_feeds ORDER BY created_at DESC LIMIT 1")[0])
    tedarikci.oku(iid)
    p = await sayfa.open(f"/is/{iid}")
    kutu = p.locator(".supply")
    await kutu.get_by_role("button", name="Hepsini seç").click()
    await kutu.get_by_role("checkbox", name="Kargo").check()
    await kutu.get_by_label("Kargo ücreti (TL)").fill("90")
    await kutu.get_by_role("button", name="Satıcı bilgimi gir").click()
    await _satici_bilgisi(p)
    await expect(kutu).to_contain_text("inceleniyor")
    _dogrula(iid)
    p = await sayfa.open(f"/is/{iid}")
    await kutu.get_by_role("checkbox", name=re.compile("Bayilik sözleşmem")).check()
    await kutu.get_by_role("button", name="5 ürünü yayınla").click()
    await expect(kutu).to_contain_text(re.compile("hazırlanıyor|satışta"), timeout=15000)
    tedarikci.oku(iid)

    p = await sayfa.open("/")
    await p.fill("#ask-input", "ürünlerim")
    await p.locator("#ask-input").press("Enter")
    urunler = p.locator("#home-say a.fd-item")
    await expect(urunler).to_have_count(4, timeout=15000)
    await expect(urunler.first).to_contain_text("TL")
    await expect(p.locator("#home-say")).to_contain_text("4 ürün satışta")
    await p.wait_for_timeout(500)
    await _tasmiyor(p)
    await sayfa.shot("urunlerim")

    await p.fill("#ask-input", baglanti)
    await p.locator("#ask-input").press("Enter")
    await expect(kart.locator(".supply")).to_contain_text("4 ürün satışta", timeout=15000)
    assert _q("SELECT count(*) FROM core.supply_feeds f JOIN core.intents i ON i.id = f.intent_id WHERE f.owner_id = %s AND i.state NOT IN ('closed', 'cancelled')", sahip)[0][0] == 1
    await sayfa.shot("ayni-baglanti")


async def test_yukleme_ana_ekranda_gorunur_ve_bitince_yenilenir(sayfa):
    """Başlattığı toplu yüklemeyi aramaz: ana ekranda durur, okuma bitince kendiliğinden yenilenir, "Gizle" o durum içindir."""
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": f"tedarikçimin ürünleri https://bayi.ornek-tedarik.com/urun.xml?key=gizli{uuid4().hex}"})
    iid = r.json()["intent_id"]
    for _ in range(100):                                                                      # sunucunun kendi denemesi (ağ yok) bitsin
        if _q("SELECT error IS NOT NULL AND locked_at IS NULL FROM core.supply_feeds WHERE intent_id = %s", iid)[0][0]:
            break
        await asyncio.sleep(0.1)
    _q("UPDATE core.supply_feeds SET locked_at = now(), due_at = now(), error = NULL WHERE intent_id = %s RETURNING id", iid)
    p = await sayfa.open("/")
    kart = p.locator(f"[data-control='{iid}']")
    await expect(kart).to_contain_text("okunuyor", timeout=15000)
    await _tasmiyor(p)
    await sayfa.shot("okunuyor")
    _q("UPDATE core.supply_feeds SET locked_at = NULL, due_at = now() + interval '9 minutes', error = 'Bağlantının sitesi bulunamadı.' WHERE intent_id = %s RETURNING id", iid)
    await expect(kart).to_contain_text("sitesi bulunamadı", timeout=15000)                   # sayfa yenilenmeden
    await expect(kart.get_by_role("button", name="Ürün bağlantısını yapıştır")).to_be_visible()
    tedarikci.oku(iid)
    p = await sayfa.open("/")
    await expect(p.locator(f"[data-control='{iid}']")).to_contain_text("5 ürün okundu")
    await p.get_by_role("button", name="Gizle", exact=True).click()
    p = await sayfa.open("/")
    await expect(p.locator(f"#rail-list a[href='/is/{iid}']")).to_have_count(1)
    await expect(p.locator(f"[data-control='{iid}']")).to_have_count(0)


async def test_tek_urun_sohbette_cekilir_ve_geri_konur(sayfa):
    """Bir ürünü satıştan çekmek için başka sayfaya gidilmez: işin kartından ürünler açılır, satırındaki düğme yeter."""
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": f"tedarikçimin ürünleri https://bayi.ornek-tedarik.com/urun.xml?key=gizli{uuid4().hex}"})
    iid = r.json()["intent_id"]
    await asyncio.to_thread(tedarikci.oku, iid)
    _q("""UPDATE core.supply_feeds SET state = 'live', due_at = now() + interval '9 minutes', config = config || '{"agreed": true, "rule": {"percent": 40, "round_to": 5}, "delivery": [{"kind": "cargo", "fee_try": 90}]}'
           || jsonb_build_object('categories', (SELECT jsonb_object_agg(key, value) FROM jsonb_each(stats -> 'types') WHERE value <> 'null')) WHERE intent_id = %s RETURNING id""", iid)
    _q("UPDATE core.intents SET phase = 'supply_live' WHERE id = %s RETURNING id", iid)
    await asyncio.to_thread(tedarikci.oku, iid)
    satista = lambda ad: _q("SELECT status = 'active' FROM core.nodes WHERE source = 'supply' AND attributes #>> '{supply,job}' = %s AND name = %s", iid, ad)[0][0]  # noqa: E731
    assert satista("Keten yazlık gömlek")
    p = await sayfa.open("/")
    await p.locator("#ask-input").fill("işlerim")
    await p.locator("#ask-input").press("Enter")
    kart = p.locator(f"[data-control='{iid}']")
    await kart.get_by_role("button", name="Ürünlere tek tek bak").click()
    satir = p.locator(".goodsc li", has_text="Keten yazlık gömlek")
    await expect(p.locator(".goodsc li", has_text="Çelik termos")).to_contain_text("Stoğu az")          # satışta olmayanın nedeni yazar
    await satir.get_by_role("button", name="Satıştan çek").click()
    await expect(satir).to_contain_text("sen çektin")
    await _tasmiyor(p)
    await sayfa.shot("cekildi")
    assert not satista("Keten yazlık gömlek") and satista("Pamuklu basic tişört")
    await satir.get_by_role("button", name="Satışa geri koy").click()
    await expect(satir).to_contain_text("hazırlanıyor")


async def test_is_secili_rolde_acilir_ve_baska_role_tasinir(sayfa):
    """İşletme rolü seçiliyken yapıştırılan bağlantının işi o rolde açılır; yanlış roldeki iş kartındaki düğmeyle taşınır."""
    await sayfa.guest()
    await sayfa.api.post("/v1/chat", json={"message": "Bisikletimi satmak istiyorum"})
    sahip = _q("SELECT owner_id FROM core.intents WHERE owner_id IS NOT NULL ORDER BY created_at DESC LIMIT 1")[0][0]
    _q("""WITH n AS (INSERT INTO core.nodes (owner_id, kind, name, attributes) VALUES (%s, 'role', 'isletme', '{"label": "İşletme"}') RETURNING id, owner_id)
          INSERT INTO core.edges (owner_id, source_id, target_id, role, status) SELECT owner_id, owner_id, id, 'holds_role', 'active' FROM n RETURNING id""", sahip)
    rolu = lambda i: _q("SELECT r.name FROM core.intents i JOIN core.edges e ON e.id = i.role_edge_id JOIN core.nodes r ON r.id = e.target_id WHERE i.id = %s", i)[0][0]  # noqa: E731

    async def yapistir(rol: str) -> str:
        p = await sayfa.open(f"/?rol={rol}")
        await p.fill("#ask-input", f"https://bayi.ornek-tedarik.com/urun.xml?key=gizli{uuid4().hex}")
        await p.locator("#ask-input").press("Enter")
        await expect(p.get_by_role("dialog").frame_locator("iframe").locator("#now .card")).to_contain_text(re.compile("ürün bağlantını", re.I), timeout=15000)
        return str(_q("SELECT intent_id FROM core.supply_feeds WHERE owner_id = %s ORDER BY created_at DESC LIMIT 1", sahip)[0][0])
    assert rolu(await yapistir("isletme")) == "isletme"

    iid = await yapistir("*")                                    # bütün roller açıkken: hangi rolde durduğu işin sohbetinde yazar
    assert rolu(iid) == "personal"
    p = await sayfa.open(f"/is/{iid}")
    await expect(p.locator("#thread")).to_contain_text("İşletme rolüme taşı")
    p = await sayfa.open("/")
    await p.locator("#ask-input").fill("işlerim")
    await p.locator("#ask-input").press("Enter")
    satir = p.locator(f"#home-say a.plink[href='/is/{iid}']")
    kart = p.locator(f"[data-control='{iid}']")
    await expect(satir.or_(kart).first).to_be_visible(timeout=15000)
    if not await kart.count():
        await satir.click()
    await kart.get_by_role("button", name="Rolünü değiştir").click()
    await expect(kart.get_by_role("group", name="Rolünü değiştir")).to_contain_text("Hangi rolüne")
    await _tasmiyor(p)
    await sayfa.shot("rol-sec")
    await kart.get_by_role("button", name="İşletme", exact=True).click()
    await expect(kart.locator(".jobc-done")).to_contain_text("İşletme")
    assert rolu(iid) == "isletme"
