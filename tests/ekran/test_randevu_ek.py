"""Randevunun eklenenleri (105): ayarlari, musterinin formu, bekleme listesi ve kapora; telefon ve bilgisayar."""
import os
import re

from playwright.async_api import expect

from tests.ekran.test_takvim import SETUP, _kayit, _kur, _saat, _tasma_yok
from tests.onayli import onayli

IBAN = "TR33 0006 1005 1978 6457 8413 26"      # saglamasi dogru ornek numara
DOLU = {**SETUP, "open": "09:00", "close": "18:00", "gap": 0, "repeat_max": 8, "waitlist": True,
        "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}, {"name": "Grup dersi", "minutes": 60, "price_try": 200, "seats": 8}],
        "extras": [{"name": "Bakım maskesi", "price_try": 100, "minutes": 30, "only": ["Saç kesimi"]}],
        "rates": [{"from": "09:00", "to": "18:00", "percent": 20}],
        "deposit": {"kind": "percent", "value": 25}, "deposit_account": {"iban": IBAN, "holder": "Örnek Kuaför"}}


async def _musteri(sayfa):
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", timezone_id="Europe/Istanbul", viewport=sayfa.page.viewport_size,
                                                       device_scale_factor=2 if os.environ.get("N3_EKRAN_KAYIT") else 1)
    p = await ctx.new_page()
    p.set_default_timeout(8000)
    p.hata = []
    p.on("pageerror", lambda e: p.hata.append(str(e)))
    return ctx, p


async def _kare(sayfa, p, el, ad):
    await _tasma_yok(p)
    await el.evaluate("(e) => e.scrollIntoView({ block: 'start' })")
    await p.screenshot(path=f"{_kayit()}/ek-{sayfa.size}-{ad}.png")


async def test_isletme_eklenenleri_kurar(sayfa):
    jid, lid = await _kur(sayfa, SETUP)
    p = await sayfa.open(f"/is/{jid}")
    f = p.locator(".bk-form")
    await f.locator(".bk-bar, .bk-sum button").first.wait_for()
    await f.locator(".bk-sum", has_text=re.compile("08:00")).get_by_role("button").first.click()
    ac = lambda t: f.locator("summary", has_text=t).click()
    kutu = lambda t: f.locator("details.bk-more", has=p.locator("summary", has_text=t))
    await ac("Randevu ayarları")
    await f.get_by_role("button", name="En çok 8").click()
    await f.get_by_label("Dolu güne bekleme listesi olsun").check()
    await ac("Ek hizmetler")
    k = kutu("Ek hizmetler")
    await k.get_by_role("button", name="+ Ek hizmet ekle").click()
    await k.get_by_label("Ek hizmetin adı").fill("Bakım maskesi")
    await k.get_by_label("Ek hizmetin fiyatı").fill("100")
    await k.get_by_label("Ek süre").select_option("30")
    await k.get_by_role("button", name="Saç kesimi").click()
    await ac("Grup ve özel saatli")
    k = kutu("Grup ve özel saatli")
    await k.get_by_label(re.compile("Fön: aynı saatte")).fill("5")
    # hizmetler adimina donup fiyat yazar, geri gelir: sonra yazdigi kisi sayisi kaybolmaz
    await f.get_by_role("button", name="2. adım").click()
    await f.get_by_label("Fön fiyatı").fill("250")
    await f.get_by_role("button", name="4. adım").click()
    await k.get_by_label(re.compile("Fön: aynı saatte")).fill("6")
    await k.get_by_label("Yalnız bazı gün ve saatlerde").last.check()
    await k.get_by_label("Başlangıç").last.select_option("14:00")
    await ac("Özel günler")
    k = kutu("Özel günler")
    await k.get_by_role("button", name="+ Özel gün ekle").click()
    await k.get_by_label("Özel gün", exact=True).fill("2099-12-31")
    await ac("Saate göre fiyat")
    k = kutu("Saate göre fiyat")
    await k.get_by_role("button", name="+ Saat aralığı ekle").click()
    await k.get_by_label("Yüzde").fill("15")
    await ac("Kapora")
    k = kutu("Kapora")
    await k.get_by_role("button", name="Bedelin yüzdesi").click()
    await k.get_by_label("Kapora tutarı").fill("25")
    await k.get_by_label("IBAN").fill(IBAN[:-1] + "7")
    await k.get_by_label("Alıcı adı").fill("Örnek Kuaför")
    await _kare(sayfa, p, k, "ayar-kapora")
    await _kare(sayfa, p, kutu("Ek hizmetler"), "ayar-ek")
    await _kare(sayfa, p, kutu("Grup ve özel saatli"), "ayar-grup")
    await f.get_by_role("button", name="Taslağa ekle").click()
    await expect(f.locator(".say")).to_contain_text("IBAN hatalı")                  # neyin yanlis oldugu yazar
    await k.get_by_label("IBAN").fill(IBAN)
    kayit = lambda r: r.request.method == "POST" and r.url.endswith("/booking")
    async with p.expect_response(kayit) as w:
        await f.get_by_role("button", name="Taslağa ekle").click()
    assert (await w.value).status == 200
    await expect(p.get_by_text(re.compile("tutarın %25")).first).to_be_visible()     # degisiklik listesinde
    async with p.expect_response(kayit) as w:
        await p.get_by_role("button", name="Yayına al").click()
    assert (await w.value).status == 200
    pub = (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]["booking"]
    assert pub["repeat_max"] == 8 and pub["waitlist"] and pub["extras"][0]["only"] == ["Saç kesimi"] and pub["deposit"] == {"kind": "percent", "value": 25}
    fon = next(s for s in pub["services"] if s["name"] == "Fön")
    assert fon["seats"] == 6 and "14:00" in fon["when_text"]
    # yeniden acinca durur
    p = await sayfa.open(f"/is/{jid}")
    f = p.locator(".bk-form")
    await f.locator(".bk-sum", has_text=re.compile("08:00")).get_by_role("button").first.click()
    await expect(f.get_by_label("Ek hizmetin adı")).to_have_value("Bakım maskesi")
    await expect(f.get_by_label("IBAN")).to_have_value(IBAN)


@onayli("randevu-kapora")
async def test_musteri_ek_hizmet_ve_duzenli_randevu_alir_kaporayi_gorur(sayfa, site):
    jid, lid = await _kur(sayfa, DOLU)
    ctx, p = await _musteri(sayfa)
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    form = p.locator("[data-block=booking]")
    ileri = form.get_by_role("button", name="İleri")
    # grup hizmeti tek basina: digeri secimden cikar
    await form.get_by_role("button", name=re.compile("Saç kesimi")).click()
    await form.get_by_role("button", name=re.compile("Grup dersi")).click()
    await expect(form.locator(".bk-svc[aria-pressed=true]:visible")).to_have_count(1)
    await ileri.click()
    await form.get_by_role("button", name="Artır").click()
    await form.get_by_role("button", name="Artır").click()
    await expect(form.locator(".cap-val")).to_have_text("3")
    await _kare(sayfa, p, form, "kisi")
    await ileri.click()
    await expect(form.locator(".slot:not([disabled]) small").first).to_contain_text("8 yer")
    await _kare(sayfa, p, form, "saat")
    await form.locator(".bk-pk").first.click()
    # ek hizmet, saat farki ve duzenli randevu
    await form.get_by_role("button", name=re.compile("Saç kesimi")).click()
    await ileri.click()
    await form.get_by_role("button", name=re.compile("Bakım maskesi")).click()
    await _kare(sayfa, p, form, "ek")
    await ileri.click()
    await form.locator(".chips.days .chip:not([disabled])").nth(2).click()
    await form.locator(".slot:not([disabled])").nth(1).click()
    await expect(form.locator(".bk-rev")).to_contain_text("580 TL")                  # 400 + %20, ek hizmete fark yok
    await form.get_by_role("button", name="Her hafta").click()
    await expect(form.locator(".bk-rep .tag")).to_have_count(4)
    await form.get_by_role("button", name="3 randevu").click()
    await expect(form.locator(".bk-rep .tag")).to_have_count(3)
    await expect(form.locator(".bk-depnote")).to_contain_text("kapora")
    await form.get_by_label("Adın").fill("Elif")
    await form.get_by_label("Telefonun").fill("0532 111 22 33")
    await form.locator("input[type=checkbox]").check()
    await _kare(sayfa, p, form, "duzenli")
    await form.get_by_role("button", name="Randevu iste").click()
    await p.locator("#notice-go").click()
    await expect(form).to_contain_text("3 randevu")
    # isletme hepsini birden onaylar
    o = await sayfa.open(f"/is/{jid}")
    await o.get_by_role("button", name=re.compile("Hepsini onayla")).first.click()
    await expect(o.locator(".bk-req .tag.shared")).to_have_count(3)
    # musteri hesabi yalniz simdi gorur
    await p.goto(site + "/panelim", wait_until="networkidle")
    dep = p.locator(".bk-dep")
    await expect(dep).to_have_count(3)
    await expect(dep.first).to_contain_text(IBAN)
    await expect(dep.first).to_contain_text("145 TL")
    await _kare(sayfa, p, dep.first, "kapora")
    # isletme takvimde "geldi" der
    o = await sayfa.open("/takvim")
    async with o.expect_response(re.compile("/v1/calendar")):      # liste gelmeden bakilirsa bos sanilir, ay ileri kayar
        await o.locator(".cal-bar").get_by_role("button", name="Liste", exact=True).click()
    await expect(o.locator(".cal-list").or_(o.get_by_text("Bu ayda, bu süzgece uyan randevu yok."))).to_be_visible()
    if not await o.locator(".cal-row").count():
        await o.get_by_role("button", name="Sonraki").click()
    await o.locator(".cal-row").first.click()
    await _kare(sayfa, o, o.locator("dialog"), "takvim-kapora")
    await o.locator("dialog").get_by_role("button", name="Kapora geldi").click()
    await expect(o.locator("dialog")).to_have_count(0)
    await p.reload(wait_until="networkidle")
    await expect(p.locator(".bk-dep")).to_have_count(2)
    await p.get_by_role("button", name="Düzenli randevumu bitir").first.click()
    await p.get_by_role("button", name=re.compile("Eminim")).first.click()
    await expect(p.locator(".bk-dep")).to_have_count(0)
    assert not p.hata, p.hata
    await ctx.close()


async def test_dolu_gune_siraya_girilir_yer_acilinca_gorunur(sayfa, site):
    jid, lid = await _kur(sayfa, {**DOLU, "rates": [], "deposit": None, "open": "09:00", "close": "10:00", "break": None})
    day, t = await _saat(sayfa.api, lid)
    ids = []
    for x in t:
        r = await sayfa.api.post("/v1/calendar", json={"listing_id": lid, "services": [{"name": "Saç kesimi", "minutes": 30}], "day": day, "time": x, "name": "Fatma Hanım"})
        ids.append(r.json()["booking_id"])
    ctx, p = await _musteri(sayfa)
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    form = p.locator("[data-block=booking]")
    await form.get_by_role("button", name=re.compile("Saç kesimi")).click()
    await form.get_by_role("button", name="İleri").click()
    await form.get_by_role("button", name="İleri").click()
    await form.locator(".bk-cal .chip.full").first.click()
    await form.get_by_role("button", name="Bu gün için sıraya gir").click()
    await form.get_by_label("Sıraya girecek kişinin adı").fill("Elif")
    await form.get_by_label("Sıraya girecek kişinin telefonu").fill("0532 111 22 33")
    await form.locator(".bk-wait input[type=checkbox]").check()
    await _kare(sayfa, p, form, "sira")
    await form.get_by_role("button", name="Sıraya gir", exact=True).click()
    await p.locator("#notice-go").click()
    await expect(form).to_contain_text("Sıradasın")
    await sayfa.api.post(f"/v1/bookings/{ids[0]}/cancel")
    o = await sayfa.open("/takvim")
    await expect(o.locator(".cal-wait")).to_contain_text("Yer açıldı")
    await expect(o.get_by_role("link", name="WhatsApp'tan haber ver")).to_be_visible()
    await _kare(sayfa, o, o.locator(".cal-wait"), "takvim-sira")
    await p.goto(site + "/panelim", wait_until="networkidle")
    ben = p.locator(".psec", has=p.get_by_role("heading", name="Beklediğin günler"))
    await expect(ben).to_contain_text("Yer açıldı")
    await _kare(sayfa, p, ben, "sira-acildi")
    await ben.get_by_role("button", name="Sıradan çık").click()
    await expect(ben).to_have_count(0)
    assert not p.hata, p.hata
    await ctx.close()
