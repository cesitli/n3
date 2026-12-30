"""Isletme sayfasi (docs/Onayli-Ekranlar.md)."""
import re
from datetime import date, timedelta
from io import BytesIO

from PIL import Image
from playwright.async_api import expect

from tests.onayli import onayli
from tests.test_booking_db import SETUP


async def _sayfa_kur(e) -> str:
    await e.guest()
    r = await e.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    assert r.status_code == 200, r.text
    r = await e.api.post(f"/v1/jobs/{r.json()['intent_id']}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return "/is/" + r.json()["url"].rsplit("/is/", 1)[1]


@onayli("sayfa-sahibi")
async def test_sahibi_sayfasini_musteri_gibi_gorur(sayfa):
    p = await sayfa.open(await _sayfa_kur(sayfa))
    await expect(p.locator(".jc-title")).to_have_text(SETUP["business_name"])
    assert await p.locator("#ssr").count() == 0
    await expect(p.get_by_text(re.compile("Sayfanı yönet"))).to_be_visible()
    await expect(p.locator(".calls button, .calls a").first).to_be_visible()


@onayli("sayfa-musteri")
async def test_musteri_onay_istenmeden_gorur_ve_kalemden_forma_gider(sayfa, site):
    adres = await _sayfa_kur(sayfa)
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    await p.goto(site + adres, wait_until="networkidle")
    await expect(p.locator("#notice")).to_be_hidden()
    assert await p.locator("#ssr").count() == 0
    await expect(p.locator(".calls button").first).to_be_visible()
    for s in SETUP["services"]:
        await expect(p.locator(".offerings li", has_text=s["name"]).first).to_be_visible()
    kalem = SETUP["services"][1]["name"]
    await p.locator(".offerings li", has_text=kalem).get_by_role("button").first.click()
    form = p.locator("[data-block=booking]")
    await expect(form).to_be_in_viewport()
    await expect(form.locator("[aria-pressed=true], .on, :checked").filter(has_text=kalem).first).to_be_visible()
    await ctx.close()


async def test_dis_klinigi_sahibi_cumlesiyle_sayfa_kurar(sayfa):
    """Klinik sahibinin cumlesi saglik bilgisi sayilmaz: riza karti yerine sayfa kurulumu acilir."""
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", "Diş kliniğim var, hastalarıma randevu vermek istiyorum")
    await p.keyboard.press("Enter")
    kurulum = p.locator("iframe").first.content_frame.locator("body")
    await expect(kurulum).to_contain_text(re.compile("Sayfa"), timeout=15000)
    await expect(p.get_by_text("özel nitelikli bilgi içeriyor")).to_have_count(0)


async def test_gorseller_adi_ve_aciklamasiyla_gorunur(sayfa, site):
    """Kapak, logo ve kalem gorseli: betiksiz sayfada (arama motoru) ve tarayicida ayni adres, ayni aciklama; dosya acilir."""
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    iid, pics = r.json()["intent_id"], {}
    buf = BytesIO()
    Image.new("RGB", (800, 600), (190, 120, 140)).save(buf, "JPEG")
    for kind in ("logo", "cover", "item"):
        r = await sayfa.api.post(f"/v1/jobs/{iid}/booking/image", params={"kind": kind}, content=buf.getvalue(),
                                 headers={"content-type": "image/jpeg"})
        assert r.status_code == 200, r.text
        pics[kind] = r.json()["id"]
    kalem = SETUP["services"][0]
    setup = {**SETUP, "logo": pics["logo"], "cover": pics["cover"], "services": [{**kalem, "photo": pics["item"]}, *SETUP["services"][1:]]}
    r = await sayfa.api.post(f"/v1/jobs/{iid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    adres = r.json()["url"]
    oku = "els => els.map(e => [e.getAttribute('src'), e.alt])"
    ctx = await sayfa.page.context.browser.new_context(java_script_enabled=False)
    duz = await ctx.new_page()
    await duz.goto(adres)
    betiksiz = await duz.locator("#ssr img").evaluate_all(oku)
    await ctx.close()
    p = await sayfa.open("/is/" + adres.rsplit("/is/", 1)[1])
    await expect(p.locator(".of-photo")).to_be_visible()
    cizilen = await p.locator("img.biz-cover, img.biz-logo, img.of-photo").evaluate_all(oku)
    assert len(cizilen) == 3 and sorted(cizilen) == sorted(betiksiz)
    for (src, alt), i in zip(cizilen, (pics["cover"], pics["logo"], pics["item"]), strict=True):
        assert src.endswith(f"-{i}.jpg") and SETUP["business_name"] in alt
    assert kalem["name"] in cizilen[2][1]
    await p.locator(".of-photo").scroll_into_view_if_needed()
    await expect(p.locator(".of-photo")).to_have_js_property("naturalWidth", 800)


@onayli("sayfa-iletisim", "sayfa-google")
async def test_isletme_telefonuyla_ve_googlea_acik_yayinlar(sayfa, site):
    """Taslaktan yayina: telefonsuz gecilmez; evden calisan adresini gizler; Google satiri isaretli gelir, sonra kapatilir."""
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    iid = r.json()["intent_id"]
    r = await sayfa.api.post(f"/v1/jobs/{iid}/booking", json={"setup": {k: v for k, v in SETUP.items() if k != "contact"}})
    assert r.status_code == 200, r.text
    p = await sayfa.open(f"/is/{iid}")
    form = p.locator(".bk-form")
    tel, google = form.get_by_label("Sayfadaki telefon"), form.get_by_label(re.compile("Google ve diğer"))
    ileri = form.get_by_role("button", name=re.compile("^İleri"))
    for _ in range(8):
        if await tel.is_visible():
            break
        await ileri.click()
    await ileri.click()
    await expect(form.get_by_text(re.compile("telefonu yaz"))).to_be_visible()
    await tel.fill("0362 123 45 67")
    await form.get_by_label("Sayfadaki açık adres").fill("Cumhuriyet Cad. No: 12")
    await form.get_by_label(re.compile("Evden çalışıyorum")).check()
    await sayfa.shot("iletisim")
    for _ in range(8):
        if await google.is_visible():
            break
        await ileri.click()
    await expect(google).to_be_checked()
    await sayfa.shot("yayinla")
    await form.get_by_label(re.compile("Şartları okudum")).check()
    await form.get_by_role("button", name=re.compile("yayınla", re.I)).last.click()
    kapat = p.get_by_role("button", name="Google'da görünmesin")
    await expect(kapat).to_be_visible()

    v = (await sayfa.api.get(f"/v1/jobs/{iid}/booking")).json()
    adres = site + "/is/" + v["url"].rsplit("/is/", 1)[1]
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    m = await ctx.new_page()
    await m.goto(adres, wait_until="networkidle")
    await expect(m.locator(".biz-contact a[href^='tel:']")).to_be_visible()
    await expect(m.get_by_text("Cumhuriyet Cad.")).to_have_count(0)
    await ctx.close()
    robots = '<meta name="robots" content="%s"'
    assert robots % "index, follow" in (await sayfa.api.get(adres)).text
    await kapat.click()
    ac = p.get_by_role("button", name="Google'da görünsün")
    await expect(ac).to_be_visible()
    assert robots % "noindex" in (await sayfa.api.get(adres)).text
    await ac.click()
    await expect(kapat).to_be_visible()


def _dolu_kurulum() -> dict:
    """Formun kaydedebildigi butun ayarlar dolu. Kalemlerin cogu hizmet: urun ayarlari yine sahibinin sectigi gibi kalmali."""
    gun = (date.today() + timedelta(days=5)).isoformat()
    return {**SETUP, "contact": {"phone": "0362 123 45 67", "address": "Cumhuriyet Cad. No: 12", "show_address": False},
            "intro": "Mahallenin kuaförü.", "capabilities": ["booking", "order", "rental", "quote"],
            "services": [
                {"name": "Saç kesimi", "minutes": 30, "price_try": 400, "seats": 3, "when": {"days": [1, 2], "from": "10:00", "to": "12:00"}},
                {"name": "Fön", "minutes": 45, "price_try": 200, "unit": "seans"},
                {"name": "Saç boyama", "variants": [{"name": "Kısa saç", "minutes": 60, "price_try": 900}, {"name": "Uzun saç", "minutes": 90}]},
                {"name": "Bakım seti", "price_try": 150, "stock": 7, "rent_units": 2}],
            "step": 15, "capacity": 2, "horizon_days": 30, "min_notice": 120, "cancel_notice": 1440, "auto": True, "gap": 10,
            "repeat_max": 4, "waitlist": True, "search": False,
            "questions": [{"label": "Kaç kişi geleceksiniz?", "required": True, "options": ["1", "2"]}],
            "online": ["Fön"], "meet_url": "https://meet.jit.si/deneme", "extras": [{"name": "Maske", "price_try": 100, "minutes": 10, "only": ["Fön"]}],
            "special": [{"date": gun, "open": "10:00", "close": "14:00"}],
            "rates": [{"days": [6], "from": "10:00", "to": "12:00", "percent": 20}],
            "deposit": {"kind": "percent", "value": 20}, "deposit_account": {"iban": "TR330006100519786457841326", "holder": "Deneme Ltd"},
            "resources": [{"name": "Ayşe", "title": "Usta", "skills": ["Fön"], "days": [1, 3], "open": "10:00", "close": "18:00", "prices": {"Fön": 250}}],
            "delivery": [{"kind": "pickup"}, {"kind": "cargo", "fee_try": 50}],
            "seo_title": "Deneme Kuaför İlkadım", "seo_description": "İlkadım'da saç kesimi, fön ve saç boyama; saatini sayfadan seç."}


@onayli("sayfa-ayar-kalir")
async def test_acip_kaydetmek_hicbir_ayari_silmez(sayfa):
    """Formda gorunmeyen ya da sorulmayan bir ayar, sayfa yeniden acilip kaydedilince sessizce silinmez."""
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    iid = r.json()["intent_id"]

    async def yaz(**govde):
        r = await sayfa.api.post(f"/v1/jobs/{iid}/booking", json={"setup": _dolu_kurulum(), **govde})
        assert r.status_code == 200, r.text

    async def ac_kaydet(durum):
        once = (await sayfa.api.get(f"/v1/jobs/{iid}/booking")).json()["setup"]
        p = await sayfa.open(f"/is/{iid}")
        async with p.expect_response(lambda x: x.request.method == "POST" and x.url.endswith(f"/{iid}/booking")) as cevap:
            await p.get_by_role("button", name="Taslak olarak kaydet").first.click()
        assert (await cevap.value).status == 200
        sonra = (await sayfa.api.get(f"/v1/jobs/{iid}/booking")).json()["setup"]
        fark = {k: (once.get(k), sonra.get(k)) for k in {*once, *sonra} if once.get(k) != sonra.get(k)}
        assert not fark, f"{durum}: {fark}"

    await yaz()
    await ac_kaydet("taslak")
    await yaz(publish=True, accept_terms=True)
    r = await sayfa.api.post(f"/v1/jobs/{iid}/booking/off")
    assert r.status_code == 200, r.text
    await ac_kaydet("yayından kalkmış")
