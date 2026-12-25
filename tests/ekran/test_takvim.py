"""Randevu takvimi ve randevunun geri kalani (104): isletme ve musteri, telefon ve bilgisayar."""
import os
import re
import tempfile
from datetime import datetime, timedelta

import psycopg
from playwright.async_api import expect

from app.agent.booking import TZ, _day_label
from tests.onayli import onayli
from tests.test_booking_db import SETUP as KUAFOR
from tests.test_flow_db import ADMIN

# baska ilde: isletme oneren denemelerin sayfalarina karismaz
SETUP = {**KUAFOR, "place": {"city": "Ordu", "district": "Altınordu"}}
ZENGIN = {**SETUP, "services": [*SETUP["services"], {"name": "Danışma", "minutes": 30}],
          "resources": [{"name": "Ayşe", "prices": {"Saç kesimi": 550}}, {"name": "Can"}],
          "questions": [{"label": "Saçın boyalı mı?", "required": True, "options": ["Evet", "Hayır"]}],
          "online": ["Danışma"], "meet_url": "https://meet.google.com/abc-defg-hij", "cancel_notice": 120}


async def _kur(e, setup) -> tuple[str, str]:
    await e.guest()
    r = await e.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    jid = r.json()["intent_id"]
    r = await e.api.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return jid, r.json()["listing_id"]


async def _saat(api, lid, svc="Saç kesimi", kac=1) -> tuple[str, list[str]]:
    s = (await api.get(f"/v1/listings/{lid}/slots", params={"services": svc})).json()
    day = [x["date"] for x in s["days"] if x["free"]][kac]
    s = (await api.get(f"/v1/listings/{lid}/slots", params={"services": svc, "day": day})).json()
    return day, [x["time"] for x in s["slots"] if x["free"]]


async def _yaz(api, lid, day, t, ad, **k):
    r = await api.post("/v1/calendar", json={"listing_id": lid, "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}], "day": day, "time": t, "name": ad, **k})
    assert r.status_code == 200, r.text
    return r.json()["booking_id"]


def _kayit() -> str:
    yol = os.environ.get("N3_EKRAN_KAYIT") or tempfile.gettempdir()
    os.makedirs(yol, exist_ok=True)
    return yol


async def _tasma_yok(p):
    assert await p.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1


async def test_isletme_takvimini_gorur_yazar_degistirir(sayfa):
    _, lid = await _kur(sayfa, ZENGIN)
    day, t = await _saat(sayfa.api, lid)
    await _yaz(sayfa.api, lid, day, t[2], "Fatma Hanım", resource="ayse", phone="0533 222 33 44")
    await _yaz(sayfa.api, lid, day, t[2], "Zehra", resource="can")
    p = await sayfa.open("/takvim")
    await expect(p.get_by_role("heading", name="Randevu takvimi")).to_be_visible()
    await p.locator(".cal-bar").get_by_role("button", name="Ay", exact=True).click()
    if day[:7] != (await p.evaluate("new Date(Date.now() + 3 * 3600e3).toISOString().slice(0, 7)")):
        await p.get_by_role("button", name="Sonraki").click()
    await expect(p.locator(".cal-month .cal-ev")).to_have_count(2)
    await _tasma_yok(p)
    await sayfa.shot("ay")
    await p.locator(".cal-cell:has(.cal-ev) .cal-no").click()
    await expect(p.locator(".cal-grid .cal-ev")).to_have_count(2)
    await sayfa.shot("gun")
    await p.locator(".cal-bar").get_by_role("button", name="Hafta", exact=True).click()
    await expect(p.locator(".cal-grid.week .cal-ev")).to_have_count(2)
    if sayfa.size == "telefon":                                          # listede ayni saattekilerin de saati yazar
        await expect(p.locator(".cal-grid.week .cal-t:visible")).to_have_count(2)
    await _tasma_yok(p)
    await sayfa.shot("hafta")
    # arama ve suzme
    await p.get_by_label("Randevularda ara").fill("fatma")
    await expect(p.locator(".cal-ev")).to_have_count(1)
    # ayrinti: hatirlatma ve saat degistirme
    await p.locator(".cal-ev").click()
    d = p.locator("dialog")
    await expect(d.get_by_role("link", name="WhatsApp'tan hatırlat")).to_be_visible()
    await sayfa.shot("ayrinti")
    await d.get_by_role("button", name="Saatini değiştir").click()
    await p.locator("dialog").get_by_label("Saat", exact=True).select_option(t[6])
    await p.locator("dialog").get_by_role("button", name="Saatini değiştir").click()
    await expect(p.locator(".cal-ev", has_text=t[6])).to_be_visible()
    # elle ekleme
    await p.get_by_label("Randevularda ara").fill("")
    await p.get_by_role("button", name="+ Randevu yaz").click()
    d = p.locator("dialog")
    await d.get_by_role("button", name="Fön · 30 dk", exact=True).click()
    await d.get_by_label("Gün").fill(day)
    await d.get_by_label("Saat", exact=True).select_option(t[10])
    await d.get_by_label("Ad", exact=True).fill("Kapıdan gelen")
    await sayfa.shot("elle")
    await d.get_by_role("button", name="Takvime yaz").click()
    await expect(p.locator(".cal-ev", has_text="Kapıdan gelen")).to_be_visible()
    # liste, CSV ve ozet
    await p.locator(".cal-bar").get_by_role("button", name="Liste", exact=True).click()
    await expect(p.locator(".cal-row")).to_have_count(3)
    async with p.expect_download() as f:
        await p.get_by_role("button", name="CSV indir").click()
    text = open(await (await f.value).path(), encoding="utf-8").read()
    assert "Kapıdan gelen" in text and "0533 222 33 44" in text
    await expect(p.locator(".cal-ns")).to_contain_text("3")
    await sayfa.shot("liste")
    # takvim baglantisi
    await p.get_by_role("button", name="Bağlantı oluştur").click()
    await expect(p.get_by_label("Takvim bağlantısı")).to_have_value(re.compile(r"/takvim/[\w-]+\.ics$"))
    await expect(p.get_by_role("link", name="Google Takvim'e ekle")).to_be_visible()
    await _tasma_yok(p)
    await sayfa.shot("baglanti")
    # yazdirma: yalniz tablo
    await p.emulate_media(media="print")
    await expect(p.locator(".cal-print table")).to_be_visible()
    await expect(p.locator(".cal-bar")).to_be_hidden()
    await p.emulate_media(media="screen")


async def test_musteri_soruyu_cevaplar_saatini_degistirir_takvime_ekler(sayfa, site):
    jid, lid = await _kur(sayfa, ZENGIN)
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", timezone_id="Europe/Istanbul", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    p.set_default_timeout(8000)
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    form = p.locator("[data-block=booking]")
    await form.get_by_role("button", name=re.compile("Saç kesimi")).click()
    await expect(form).to_contain_text("400 TL")
    await form.get_by_role("button", name="İleri").click()
    await form.get_by_role("button", name="Ayşe").click()
    await expect(form.locator(".help", has_text="Toplam")).to_contain_text("550 TL")     # kisinin kendi fiyati
    await form.locator(".chips.days .chip:not([disabled])").nth(1).click()
    await form.locator(".slot:not([disabled])").nth(3).click()
    await form.get_by_label("Adın").fill("Elif")
    await form.get_by_label("Telefonun").fill("0532 111 22 33")
    await form.locator("input[type=checkbox]").check()
    await form.get_by_role("button", name="Randevu iste").click()
    await expect(form).to_contain_text("sorusunu cevapla")
    await form.get_by_role("button", name="Evet").click()
    await form.get_by_role("button", name="Randevu iste").click()
    # ilk ziyaretci: aydinlatma metnini burada okur, istegi kendiliginden gider
    await p.locator("#notice-ok").check()
    await p.locator("#notice-go").click()
    await expect(form).to_contain_text("İsteğin iletildi")
    # isletme istegi cevaplariyla gorur, onaylar
    o = await sayfa.open(f"/is/{jid}")
    row = o.locator(".bk-req", has_text="Elif")
    await expect(row).to_contain_text("Saçın boyalı mı? Evet")
    await expect(o.get_by_role("link", name="Takvimi aç")).to_be_visible()
    await row.get_by_role("button", name="Onayla").click()
    await expect(o.locator(".bk-req", has_text="Elif")).to_contain_text("Onaylandı")
    # musteri: takvime ekle ve saat degistir
    await p.goto(site + "/panelim", wait_until="networkidle")
    ben = p.locator(".psec", has=p.get_by_role("heading", name="Randevularım"))
    await expect(ben.get_by_role("link", name="Takvime ekle")).to_be_visible()
    await ben.get_by_role("button", name="Saatini değiştir").click()
    # yarin: bugunun saatleri aksam azalir, gece gun listeden cikar; deneme gunun saatine bagli olmasin
    gun = ben.locator(".chips.days .chip", has_text=_day_label(datetime.now(TZ).date() + timedelta(days=1)))
    await gun.click()
    await expect(gun).to_have_class(re.compile(r"\bon\b"))
    await ben.locator(".slot:not([disabled])").nth(6).click()
    await ben.get_by_role("button", name="Bu saati iste").click()
    await expect(ben).to_contain_text("randevun durur")
    await expect(ben.locator(".plink")).to_have_count(2)
    await ctx.close()
    o = await sayfa.open("/takvim")
    await o.get_by_role("button", name="Gün", exact=True).click()
    await o.get_by_role("button", name="Sonraki", exact=True).click()      # istenen gun: yarin
    await expect(o.locator(".phead .tag")).to_contain_text("1 istek bekliyor")


async def test_ayarlar_kurulumdan_yazilir_ve_durur(sayfa):
    jid, lid = await _kur(sayfa, {**ZENGIN, "questions": [], "online": [], "meet_url": None})
    p = await sayfa.open(f"/is/{jid}")
    f = p.locator(".bk-form")
    await f.locator(".bk-sum", has_text="ekip: Ayşe").get_by_role("button").first.click()
    await f.get_by_text("Randevu ayarları", exact=True).click()
    await f.get_by_label("Boş saate gelen randevu").check()
    await f.get_by_text("Müşteriye sorular", exact=False).first.click()
    await f.get_by_role("button", name="+ Soru ekle").click()
    await f.get_by_label("Soru", exact=True).fill("Kaç kişi geleceksiniz?")
    await f.get_by_label("Seçenekler").fill("1, 2, 3 ve üstü")
    await f.get_by_text("Çevrim içi görüşme", exact=False).first.click()
    await f.locator("details", has_text="Hangileri çevrim içi").get_by_role("button", name="Danışma").click()
    await f.get_by_label("Görüşme bağlantısı").fill("zoom.us/j/123456")
    await sayfa.shot("ayarlar")
    # yayindayken sartlar yenilenmis sayfa: taslak cubugunda okunup onaylanir
    with psycopg.connect(ADMIN) as c:
        c.execute("""UPDATE core.edges SET attributes = attributes - 'booking_terms' WHERE attributes ? 'booking_terms'
                      AND owner_id = (SELECT owner_id FROM core.intents WHERE id = %s)""", (jid,))
    await f.get_by_role("button", name="Taslağa ekle").click()
    await expect(p.get_by_text(re.compile("Kendiliğinden onay")).first).to_be_visible()     # degisiklik listesinde
    await p.get_by_role("button", name="Yayına al").click()
    await expect(p.get_by_text(re.compile("Şartlar yenilendi"))).to_be_visible()
    await p.get_by_label("Sayfa şartlarını onaylıyorum").check()
    async with p.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/booking")) as f:
        await p.get_by_role("button", name="Yayına al").click()
    assert (await f.value).status == 200
    pub = (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]["booking"]
    assert pub["auto"] and pub["questions"][0]["options"] == ["1", "2", "3 ve üstü"] and pub["online"] == ["Danışma"]
    assert pub["resources"][0]["prices"] == {"Saç kesimi": 550} and pub["cancel_notice"] == 120


async def test_ilk_ziyaretci_ve_sayfasi_olmayan(sayfa):
    p = await sayfa.open("/takvim")
    await expect(p.locator("#notice, dialog, [role=dialog]").first).to_be_visible()   # once aydinlatma metni
    await sayfa.guest()
    p = await sayfa.open("/takvim")
    await expect(p.get_by_role("link", name="Sayfa kur")).to_be_visible()


@onayli("randevu-kendiliginden")
async def test_kendiliginden_onay_isletme_acinca_olur(sayfa, site):
    jid, lid = await _kur(sayfa, SETUP)
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", timezone_id="Europe/Istanbul", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    p.set_default_timeout(8000)
    for acik in (False, True):
        r = await sayfa.api.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "auto": acik}, "publish": True})
        assert r.status_code == 200, r.text
        await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
        form = p.locator("[data-block=booking]")
        await form.locator("fieldset").first.get_by_role("button").first.click()
        await form.get_by_role("button", name="İleri").click()
        await form.locator(".chips.days .chip:not([disabled])").nth(1).click()
        await form.locator(".slot:not([disabled])").first.click()
        await form.get_by_label("Adın").fill("Elif")
        await form.get_by_label("Telefonun").fill("0532 111 22 33")
        await form.locator("input[type=checkbox]").check()
        await form.locator(".iform .btn.primary").click()
        if not acik:
            await p.locator("#notice-ok").check()
            await p.locator("#notice-go").click()
        await expect(form.get_by_role("heading")).to_contain_text(re.compile("onaylandı" if acik else "iletildi"))
    await ctx.close()
    durum = [b["status"] for b in (await sayfa.api.get(f"/v1/jobs/{jid}/booking")).json()["requests"]]
    assert sorted(durum) == ["confirmed", "pending"]


async def test_musteri_formu_adim_adim(sayfa, site):
    """Hizmet, kaydındaki secenekleri, kisi, takvimden gun ve saat, bilgiler. Hicbir adim bos durmaz; isaretlenen isletmeye gider."""
    renk = [{"label": "Renk", "v": ["kırmızı", "pembe", "nude"]}, {"label": "Şekil", "v": ["badem", "kare"]}, {"label": "Marka", "v": "tek"}]
    jid, lid = await _kur(sayfa, {**ZENGIN, "questions": [], "horizon_days": 60, "services": [
        {"name": "Tasarım", "minutes": 60, "price_try": 700, "specs": renk},
        {"name": "Bakım", "minutes": 45, "variants": [{"name": "kısa", "price_try": 300}, {"name": "uzun", "price_try": 500}]},
        {"name": "Danışma", "minutes": 30}], "resources": [{"name": "Ayşe"}, {"name": "Can", "skills": ["Danışma"]}]})
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", timezone_id="Europe/Istanbul", viewport=sayfa.page.viewport_size, device_scale_factor=2 if os.environ.get("N3_EKRAN_KAYIT") else 1)
    p = await ctx.new_page()
    p.set_default_timeout(8000)
    hata = []
    p.on("pageerror", lambda e: hata.append(str(e)))
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    form = p.locator("[data-block=booking]")
    ileri, geri = form.get_by_role("button", name="İleri"), form.get_by_role("button", name="Geri")

    async def kare(ad):
        await _tasma_yok(p)
        await form.evaluate("(e) => e.scrollIntoView({ block: 'start' })")
        await p.screenshot(path=f"{_kayit()}/form-{sayfa.size}-{ad}.png")
    await expect(ileri).to_be_disabled()
    await kare("1-hizmet")
    # secenekli kalem: yanindaki dugme yalniz kendi seceneklerini gosterir, digerleri tek dokunusla gelir
    await p.locator(".offerings li", has_text="Bakım").get_by_role("button").first.click()
    await expect(form.locator(".bk-svc:visible")).to_have_count(2)
    await form.get_by_role("button", name="Bütün hizmetleri göster").click()
    await expect(form.locator(".bk-svc:visible")).to_have_count(4)
    # kalemin yanindaki dugme: secili gelir, sonraki adim acilir
    await p.locator(".offerings li", has_text="Tasarım").get_by_role("button").first.click()
    await expect(form.locator("legend:visible")).to_have_text("Nasıl olsun?")
    await expect(form.get_by_role("group", name="Marka")).to_have_count(0)            # tek degerli olan secenek degildir
    await form.get_by_role("button", name="pembe").click()
    await form.get_by_role("button", name="badem").click()
    await kare("2-secenek")
    await ileri.click()
    await expect(form.get_by_role("button", name="Can")).to_have_count(0)             # bu isi yapmiyor
    await kare("3-kisi")
    await form.get_by_role("button", name="Ayşe").click()
    await expect(form.locator(".slot").first).to_be_visible()
    await expect(form.get_by_role("button", name="Sonraki")).to_be_enabled()
    await form.get_by_role("button", name="Sonraki").click()
    await expect(form.get_by_role("button", name="Sonraki")).to_be_disabled()
    await form.get_by_role("button", name="Önceki").click()
    await form.locator(".chips.days .chip:not([disabled])").nth(2).click()
    await expect(form.locator(".chips.days .chip.on")).to_have_count(1)
    await kare("4-saat")
    await form.locator(".slot:not([disabled])").nth(2).click()
    await expect(form.locator(".bk-rev")).to_contain_text("Renk: pembe, Şekil: badem")
    await expect(form.locator(".bk-rev")).to_contain_text("700 TL")
    # geri donulur, secilenler durur
    await geri.click()
    await expect(form.locator(".slot.on")).to_have_count(1)
    await form.locator(".bk-pk", has_text="Tasarım").click()
    await expect(form.locator(".bk-svc[aria-pressed=true]:visible")).to_contain_text("Tasarım")
    await form.locator(".bk-bar").last.click()
    await form.get_by_role("button", name="Randevu iste").click()
    await expect(form).to_contain_text("Adını yaz.")
    await form.get_by_label("Adın").fill("Elif")
    await form.get_by_label("Telefonun").fill("0532 111 22 33")
    await form.get_by_label("Not").fill("Çiçek de olabilir")
    await form.locator("input[type=checkbox]").check()
    await kare("5-bilgi")
    await form.get_by_role("button", name="Randevu iste").click()
    await p.locator("#notice-ok").check()
    await p.locator("#notice-go").click()
    await expect(form).to_contain_text("İsteğin iletildi")
    await kare("6-bitti")
    assert not hata, hata
    await ctx.close()
    o = await sayfa.open(f"/is/{jid}")
    await expect(o.locator(".bk-req", has_text="Elif")).to_contain_text("Renk: pembe, Şekil: badem. Çiçek de olabilir")
