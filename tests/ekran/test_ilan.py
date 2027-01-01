"""Isin yayin adimi, yayindaki ilan (docs/Onayli-Ekranlar.md). Tur ve islem sozlukten secilir."""
import re

import pytest
from playwright.async_api import Error, expect

from app import catalog
from tests.ekran import isler
from tests.onayli import onayli
from tests.test_listing_photos_db import _jpeg

RESIM = [{"name": f"{n}.jpg", "mimeType": "image/jpeg", "buffer": _jpeg(n, 640)} for n in (1, 5)]
DUZEN = pytest.mark.parametrize("urun", [True, False], ids=["urun", "genel"])


async def _ac(e, **kw):
    x = await isler.yayin_adimi(e, **kw)
    p = await e.open(f"/is/{x['id']}")
    await expect(p.locator(".preview")).to_be_visible()
    return x, p


def _degerler(x: dict) -> list[str]:
    """Ilanda gorunmesi gereken butun degerler; coklu secimde her biri ayri."""
    out = []
    for a in x["cevaplar"]:
        by = {o["id"]: o["label"] for o in a["comp"].get("options") or []}
        out += [by[i] for i in a["raw"]] if isinstance(a["raw"], list) else [str(a["value"])]
    return out


async def _hepsi_var(kutu, degerler) -> None:
    metin = " ".join((await kutu.inner_text()).split())
    yok = [d for d in degerler if d not in metin]
    assert not yok, f"Ekranda gorunmeyen bilgiler: {yok}"


@onayli("is-bastan-yayina")
async def test_cumleden_yayina(sayfa):
    """Kartlar icerigine bakilmadan ilerletilir: her zorunlu soruda ilk secenek, sayi alanina sayi."""
    from app import directory
    p = sayfa.page
    await sayfa.guest()
    await sayfa.open("/")
    tur, islem = next((t, k) for t in directory.page_types() for k in t.say if (t.key, k) in isler.sunan_isler())
    await p.fill("#ask-input", tur.say[islem] + ", Samsun Atakum")
    await p.click("#ask-go")
    f = p.frame_locator(".flow-box iframe")
    kart = f.locator("form.card:visible").last
    for _ in range(15):
        await expect(kart.or_(f.locator(".preview:visible")).last).to_be_visible()
        if await f.locator(".preview").count():
            break
        try:
            dugum = await kart.element_handle(timeout=2000)
            for i in await dugum.query_selector_all("input[inputmode=numeric], input[inputmode=decimal]"):
                if await i.is_visible() and not await i.input_value():
                    await i.fill("450")
            await dugum.evaluate("""(k) => { for (const g of k.querySelectorAll('.chips')) { const b = [...g.querySelectorAll('button.chip:not(.esc)')];
                if (b.length && !b.some((x) => x.classList.contains('on'))) b[0].click(); } }""")
            await (await dugum.query_selector_all("button.primary"))[-1].click(timeout=2000)
            await dugum.wait_for_element_state("hidden")
        except Error:      # kart bu arada yenilendi: ekrandaki yenisiyle surer
            continue
    await expect(f.locator(".photos")).to_be_visible()
    await expect(f.locator(".preview")).to_contain_text("450")
    await f.get_by_label(re.compile("Şartları okudum")).check()
    await f.get_by_role("button", name=re.compile("yayınla", re.I)).last.click()
    await expect(f.get_by_role("button", name="Yayından kaldır")).to_be_visible()


@DUZEN
@onayli("yayin-resim", "yayin-resim-ustte")
async def test_resim_eklenir_kapak_secilir_kaldirilir(sayfa, urun):
    _, p = await _ac(sayfa, urun=urun)
    ekle = p.locator(".photos").get_by_role("button", name=re.compile("Resim ekle"))
    await expect(ekle).to_be_visible()
    sira = await p.evaluate("""() => { const y = (s) => { const n = document.querySelector('.preview ' + s); return n ? n.getBoundingClientRect().top : 1e9; };
        return { resim: y('.photos'), metin: y('.anl'), bilgi: y('.flist') }; }""")
    assert sira["resim"] < min(sira["metin"], sira["bilgi"]), f"Resim ekleme alani asagida kaldi: {sira}"
    async with p.expect_file_chooser() as secici:
        await ekle.click()
    await (await secici.value).set_files(RESIM)
    liste = p.locator(".photo-list li")
    await expect(liste).to_have_count(2)
    ikinci = await liste.nth(1).locator("img").get_attribute("src")
    await liste.nth(1).get_by_role("button", name=re.compile("kapak yap")).click()
    await expect(liste.first.locator("img")).to_have_attribute("src", ikinci)
    await liste.nth(1).get_by_role("button", name=re.compile("kaldır")).click()
    await expect(liste).to_have_count(1)
    assert await liste.first.locator("img").evaluate("(i) => i.decode().then(() => i.naturalWidth > 0)")


@DUZEN
@onayli("ilan-bilgi-kaybolmaz")
async def test_yayin_adiminda_butun_bilgiler(sayfa, urun):
    x, p = await _ac(sayfa, urun=urun)
    await _hepsi_var(p.locator(".preview"), _degerler(x))


@onayli("yayin-urun")
async def test_urunun_adi_ve_fiyati_yayin_adiminda_duzelir(sayfa):
    x, p = await _ac(sayfa, urun=True, tutar=None)
    kutu = p.locator(".preview")
    for i in catalog.listing_for(x["tur"])["options"]:
        a = next(a for a in x["cevaplar"] if a["id"] == i)
        await expect(kutu.locator(".pr-opts").get_by_text(a["label"], exact=True)).to_be_visible()
    await kutu.get_by_role("button", name="Fiyat yaz").click()
    await kutu.locator(".pr-price input").fill("1.250")
    await kutu.locator(".pr-price").get_by_role("button", name="Kaydet").click()
    await expect(kutu.locator(".pr-money")).to_contain_text(re.compile(r"1\.?250"))
    await kutu.get_by_role("button", name="Adı değiştir").click()
    await kutu.locator(".pr-name input").fill("Denemelik ürün adı")
    await kutu.locator(".pr-name").get_by_role("button", name="Kaydet").click()
    await expect(kutu.locator(".pr-name h4")).to_have_text("Denemelik ürün adı")
    await expect(kutu.locator(".pr-money")).to_contain_text(re.compile(r"1\.?250"))


@DUZEN
@onayli("yayin-metin", "yayin-google")
async def test_metin_onerilir_onaylanmadan_yayina_girmez(sayfa, urun):
    x, p = await _ac(sayfa, urun=urun)
    kutu = p.locator(".preview .anl")
    kullan = kutu.get_by_role("button", name="Bunu kullan")
    await expect(kullan).to_be_enabled()
    for ad in ("Kendim düzelteyim", "Metin olmasın"):
        await expect(kutu.get_by_role("button", name=ad)).to_be_visible()
    lid = await isler.yayinla(sayfa, x["id"])
    ilan = (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]
    assert not ilan.get("text"), "Onaylanmayan metin yayina girdi"
    google = p.locator(".preview .gg")
    await expect(google.locator(".gg-t")).not_to_be_empty()
    await expect(google.locator(".gg-d")).to_contain_text("450")
    await expect(google.get_by_role("button", name=re.compile("Yeri değiştir|İl ekle"))).to_be_visible()
    metin = " ".join((await kutu.locator("p").first.evaluate("(p) => [...p.childNodes].filter((n) => !n.matches || !n.matches('button')).map((n) => n.textContent).join('')")).split())
    await kullan.click()
    await expect(kullan).to_have_count(0)
    ilan = (await sayfa.api.get(f"/v1/listings/{lid}")).json()["listing"]
    assert ilan["text"] and ilan["text"][:40] in metin


@onayli("yayin-metin")
async def test_eksik_bilgi_metnin_icinden_eklenir(sayfa):
    key, kind = isler.sec(urun=True)
    _, p = await _ac(sayfa, urun=True)
    # butun alanlar dolu olabilir: eksik kalan ilk soru yanitlanir
    soru = p.locator(".anl-q")
    await expect(soru).to_be_visible()
    secenek = soru.locator("button.chip:not(.esc)").first
    ad = await secenek.inner_text()
    await secenek.click()
    if await soru.get_by_role("button", name="Ekle").count():
        await soru.get_by_role("button", name="Ekle").click()
    await expect(p.locator(".preview .flist, .preview .pr-opts").filter(has_text=ad).first).to_be_visible()


@DUZEN
@onayli("ilan-sayfasi", "ilan-secenek", "ilan-arama")
async def test_yayindaki_ilan_ilk_kez_gelene_eksiksiz(sayfa, urun, site):
    x = await isler.yayin_adimi(sayfa, urun=urun)
    for r in RESIM:
        r = await sayfa.api.post(f"/v1/jobs/{x['id']}/photos", content=r["buffer"], headers={"content-type": "image/jpeg"})
        assert r.status_code == 200, r.text
    t = (await sayfa.api.post(f"/v1/jobs/{x['id']}/text", json={"op": "suggest"})).json()
    t = (await sayfa.api.post(f"/v1/jobs/{x['id']}/text", json={"op": "use", "text": t["text"]})).json()
    lid = await isler.yayinla(sayfa, x["id"])

    # yeni ziyaretci: oturum ve onay yok
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    await expect(p.locator("#notice")).to_be_hidden()
    assert await p.locator("#ssr").count() == 0, "Duz HTML hali uygulamanin ustunde kaldi"
    await expect(p.locator("h1:visible")).to_have_count(1)
    assert await p.locator(".fotolar img").first.evaluate("(i) => i.decode().then(() => i.naturalWidth > 0)")
    await expect(p.locator(".foto-serit button")).to_have_count(2)
    await _hepsi_var(p.locator("#job"), [*_degerler(x), t["text"]])
    if urun:
        secilen = p.locator(".pr-opts .pr-opt").first.locator("button").first
        ad = await secilen.inner_text()
        await secilen.click()
    mesaj = p.locator("[data-block=message]")
    await mesaj.get_by_role("button").first.click()
    await expect(mesaj.get_by_label("Not", exact=True)).to_be_visible()
    if urun:
        assert ad in await mesaj.get_by_label("Not", exact=True).input_value()
    await ctx.close()

    # arama motorunun gordugu hal
    html = (await sayfa.api.get(f"/is/{lid}", headers={"accept": "text/html"}, follow_redirects=True)).text
    ssr = html[html.index('id="ssr"'):html.index("</article>")]
    assert ssr.count("/gorsel/") >= 2 and t["text"][:40] in ssr
    yok = [d for d in _degerler(x) if d not in ssr]
    assert not yok, f"Google'a giden sayfada olmayan bilgiler: {yok}"
    assert re.search(r'<meta name="description" content="450 TL', html)
    assert "application/ld+json" in html


@onayli("aydinlatma-pencere", "ilan-sayfasi")
async def test_ilana_ilk_kez_gelen_istegini_pencerede_onaylayip_gonderir(sayfa, site):
    x = await isler.yayin_adimi(sayfa, urun=False)
    lid = await isler.yayinla(sayfa, x["id"])
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    mesaj = p.locator("[data-block=message]")
    await mesaj.get_by_role("button").first.click()
    for kutu in await mesaj.locator("input[type=text], textarea").all():
        await kutu.fill("Ayşe")
    for onay in await mesaj.locator("input[type=checkbox]").all():
        await onay.check()
    gonder = mesaj.get_by_role("button").last
    await gonder.click()
    d = p.get_by_role("dialog")
    await expect(d.locator("#notice-go")).to_be_in_viewport(ratio=1)
    await p.keyboard.press("Escape")                                 # vazgecince yazdiklari durur
    await expect(d).to_have_count(0)
    await expect(mesaj.get_by_label("Not", exact=True)).to_have_value("Ayşe")
    await gonder.click()
    async with p.expect_response(lambda r: r.request.method == "POST" and "/v1/session/" not in r.url and r.ok):
        await d.locator("#notice-go").click()
    await expect(d).to_have_count(0)
    await expect(mesaj.get_by_role("button", name="Telefonla kaydet")).to_be_visible()      # misafir cevabi kacirmasin
    await ctx.close()


@onayli("ilan-urun-duzen")
async def test_urun_ilani_fiyat_ve_dugme_hep_elde(sayfa, site):
    """Fiyat, secenek ve satici ilk kartta, bilgiler kendi kartinda. Telefonda fiyat ve dugme ekranin altinda durur, not kutusunu ortmez."""
    x = await isler.yayin_adimi(sayfa, urun=True)
    await sayfa.api.post(f"/v1/jobs/{x['id']}/photos", content=RESIM[0]["buffer"], headers={"content-type": "image/jpeg"})
    lid = await isler.yayinla(sayfa, x["id"])
    ctx = await sayfa.page.context.browser.new_context(locale="tr-TR", viewport=sayfa.page.viewport_size)
    p = await ctx.new_page()
    await p.goto(f"{site}/is/{lid}", wait_until="networkidle")
    await expect(p.locator("#jobcard .pr-seller")).to_contain_text("Atakum")
    await expect(p.locator(".pr-details li").first).to_be_visible()
    fiyat, dugme = p.locator(".pr-money:visible"), p.locator("#jobcard button.primary:visible")
    await expect(fiyat.last).to_be_in_viewport()
    await expect(dugme).to_have_count(1)
    if sayfa.size == "telefon":
        await expect(dugme).to_be_in_viewport(ratio=1)
    await dugme.click()
    mesaj = p.locator("[data-block=message]")
    await expect(mesaj.get_by_label("Not", exact=True)).to_be_in_viewport(ratio=1)
    if sayfa.size == "telefon":
        await expect(p.locator(".pr-bar")).to_be_hidden()
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"), "Sayfa yana tasiyor"
    # turun giris sayfasina giden yol calisir
    r = await sayfa.api.get(await p.locator(".pr-crumbs a").last.get_attribute("href"))
    assert r.status_code == 200
    await ctx.close()


@onayli("ilan-fiyat-sor")
async def test_fiyati_yazilmamis_urunde_fiyat_sorulur(sayfa):
    x = await isler.yayin_adimi(sayfa, urun=True, tutar=None)
    lid = await isler.yayinla(sayfa, x["id"])
    sayfa.api.cookies.clear()
    await sayfa.guest()
    p = await sayfa.open(f"/is/{lid}")
    secenek = p.locator(".pr-opts button").first
    ad = await secenek.inner_text()
    await secenek.click()
    await p.locator("#jobcard").get_by_role("button", name="Fiyat sor").locator("visible=true").click()
    not_ = p.locator("[data-block=message]").get_by_label("Not", exact=True)
    await expect(not_).to_have_value(re.compile(rf"fiyat.*{re.escape(ad)}", re.I))
