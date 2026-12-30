"""Ana ekran ve giris sayfalari (docs/Onayli-Ekranlar.md)."""
import asyncio
import re
from urllib.parse import quote, unquote
from uuid import uuid4

import httpx
import psycopg
import pytest
from playwright.async_api import expect

from app import actions, catalog, directory, equation
from app.places.tr import capital
from tests.ekran import isler
from tests.onayli import onayli
from tests.test_guide_db import _finish


async def _ana(e, path="/"):
    await e.guest()
    p = await e.open(path)
    await expect(p.locator("#eq .eq-row").first).to_be_visible()
    return p


def _satir(p, ad: str):
    return p.locator("#eq .eq-row").filter(has=p.locator(".eq-k", has_text=re.compile(f"^{ad}$", re.I)))


@onayli("ana-denklem")
async def test_denklemin_butun_satirlari_bos_ekranda_acik(sayfa):
    p = await _ana(sayfa)
    for ad in ("Kim", "Rol", "Ne", "İşlem", "Sonuç"):
        await expect(_satir(p, ad).locator(".eq-v .chip").first).to_be_visible()
    with psycopg.connect(isler.ADMIN) as c:
        aktorler = [r[0] for r in c.execute("""SELECT attributes ->> 'label' FROM core.nodes WHERE owner_id IS NULL AND kind = 'actor_type'
                     AND status = 'active' AND coalesce(jsonb_array_length(attributes -> 'parents'), 0) = 0""")]
        assert any(r[0] == "ai" for r in c.execute("SELECT name FROM core.nodes WHERE owner_id IS NULL AND kind = 'actor_type' AND status = 'active'"))
    for ad in aktorler:
        await expect(_satir(p, "Kim").get_by_text(ad, exact=True)).to_be_visible()


@onayli("ana-dokunarak", "is-pencere")
async def test_is_dokunarak_kurulur_ve_pencerede_baslar(sayfa):
    p = await _ana(sayfa)
    # turu ve islemi sozlukten: alt turu ve kendi cumlesi olan ilk tur
    ust, alt, islem = next((catalog.get(t.parents[0]), t, k) for t in directory.page_types()
                           if t.parents and not catalog.get(t.parents[0]).parents for k in directory.sentences(t))
    git = p.locator("#eq .eq-go")
    await expect(git).to_be_disabled()
    await _satir(p, "Ne").get_by_role("button", name=capital(ust.label), exact=True).click()
    await _satir(p, "Ne").get_by_role("button", name=capital(alt.label), exact=True).click()
    await _satir(p, "İşlem").get_by_role("button", name=actions.get(islem).label, exact=True).click()
    assert alt.label.lower()[:4] in (await p.input_value("#ask-input")).lower()
    await git.click()
    pencere = p.locator(".flow-box")
    await expect(pencere).to_be_visible()
    await expect(pencere.locator(".flow-steps")).to_contain_text(re.compile(r"Aşama \d"))
    await expect(p.frame_locator(".flow-box iframe").locator("form.card").first).to_be_visible()
    await expect(p.locator("#home-say .bubble").first).to_be_attached()      # sohbet arkada durur


@onayli("ana-rol")
async def test_rol_satirinda_gruplar_ve_meslekler(sayfa):
    p = await _ana(sayfa)
    rol = _satir(p, "Rol")
    await rol.get_by_role("button", name=re.compile("Rol seç")).click()
    with psycopg.connect(isler.ADMIN) as c:
        grup, yaygin = c.execute("""SELECT attributes ->> 'group_label', attributes ->> 'label' FROM core.nodes
                                     WHERE owner_id IS NULL AND kind = 'role_template' AND status = 'active' LIMIT 1""").fetchone()
        sektor, meslek = c.execute("""SELECT s.attributes ->> 'label', o.attributes ->> 'label' FROM core.nodes o
                                       JOIN core.nodes s ON s.kind = 'sector' AND s.owner_id IS NULL AND o.attributes -> 'parents' ? s.name
                                      WHERE o.owner_id IS NULL AND o.kind = 'occupation' AND o.status = 'active' AND o.visibility = 'public' LIMIT 1""").fetchone()
    for ust, ad in ((grup, yaygin), (sektor, meslek)):
        await rol.get_by_role("button", name=ust, exact=True).click()
        await expect(rol.get_by_role("button", name=ad, exact=True)).to_be_visible()
        await rol.get_by_role("button", name="Geri", exact=True).click()
        await rol.get_by_role("button", name=re.compile("Rol seç")).click()
    await rol.get_by_role("button", name=grup, exact=True).click()
    await rol.get_by_role("button", name=yaygin, exact=True).click()
    await expect(rol.locator(".chip.on")).to_have_text(yaygin)


@onayli("ana-ipucu")
async def test_yazarken_ipucu_gelir_dokununca_secilir(sayfa):
    p = await _ana(sayfa)
    cumle = next(x for a in actions.current().ordered() for x in a.examples if {"type", "journey"} <= set(equation.guess(x)))
    await p.fill("#ask-input", cumle)
    for ad in ("İşlem", "Ne"):
        ipucu = _satir(p, ad).locator(".chip.ai")
        await expect(ipucu).to_be_visible()
        await ipucu.click()
        await expect(_satir(p, ad).locator(".chip.on")).to_be_visible()


@onayli("ana-tanitim-yok", "ana-butun-turler")
async def test_tanitim_metni_yok_butun_turler_gorunur(sayfa):
    p = await _ana(sayfa)
    assert "nasıl çalışır" not in (await p.locator("body").inner_text()).lower()
    ozet = p.locator("#home details", has=p.locator("a[href='/samsun']")).locator("summary")
    await expect(ozet).to_be_visible()
    await ozet.click()
    await expect(p.locator("#home details a[href='/samsun']")).to_be_visible()
    from app.places.tr import IL
    adresler = set(await p.locator("#home details a").evaluate_all("l => l.map((a) => a.getAttribute('href'))"))
    assert {"/" + directory.part(c) for c in IL.values()} <= adresler
    assert {directory.country_path(t.key) for t in directory.page_types() if t.parents and not catalog.get(t.parents[0]).parents} <= adresler


@onayli("giris-ilk-ziyaret")
async def test_giris_sayfasi_ilk_ziyarette_gorunur_ve_isi_baslatir(sayfa):
    p = await sayfa.open(directory.path("Samsun", "İlkadım", isler.rehber_turu().key))
    await expect(p.locator("#ssr h1")).to_be_in_viewport()
    baslat = p.locator("#ssr [data-start]").first
    await expect(baslat).to_be_visible()
    await baslat.click()
    await p.click("#notice-go")
    await expect(p.frame_locator(".flow-box iframe").locator("form.card").first).to_be_visible()


@onayli("aydinlatma-pencere")
async def test_aydinlatma_metni_pencerede_kapatilinca_sayfa_durur(sayfa):
    istek = []
    sayfa.page.on("request", lambda r: istek.append(r.url) if r.method == "POST" or "guess" in r.url else None)
    p = await sayfa.open("/")
    d = p.get_by_role("dialog")
    for boy in (None, 480):          # kisa ekranda da dugme ve baglanti kaydirmadan gorunur
        if boy:
            await p.set_viewport_size({"width": p.viewport_size["width"], "height": boy})
        await expect(d.locator("#notice-go")).to_be_in_viewport(ratio=1)
        await expect(d.locator("a[href='/gizlilik-ve-kvkk']")).to_be_in_viewport(ratio=1)     # tam metnin baglantisi
        if not boy:                  # ozet kisadir: olagan ekranda kaydirmadan okunur
            await expect(d).to_contain_text("Veri sorumlusu")
            assert len((await d.locator(".notice-text").inner_text()).split()) <= 40      # kisa kalir; gerisi baglantida
            await expect(d.locator("input")).to_have_count(0)
            await expect(d.get_by_role("button")).to_have_count(1)     # tek dugme
            assert await d.locator(".notice-text").evaluate("(x) => x.scrollHeight <= x.clientHeight + 1")
        await sayfa.shot("aydinlatma")
        assert await d.evaluate("(x) => { const r = x.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.right <= innerWidth }")
    await expect(p.locator("#eq .eq-row").first).to_be_visible()     # arkada ana ekran durur
    await p.keyboard.press("Escape")
    await expect(d).to_have_count(0)
    # kapatan kisi sayfayi gorur; metin okunmadan yazdigi sunucuya gitmez, is baslatirken yeniden sorulur
    await p.fill("#ask-input", "Evimi boyatmak istiyorum")
    await p.wait_for_timeout(600)
    await p.locator("#ask-input").press("Enter")
    await expect(d).to_have_count(1)
    assert not istek, istek
    await d.locator("#notice-go").click()
    await expect(p.frame_locator(".flow-box iframe").locator("form.card").first).to_be_visible()


@pytest.mark.parametrize("eski", ["v3", "v4"])
async def test_isleme_degisince_metin_bir_kez_yeniden_sorulur(sayfa, eski):
    """Sohbet artik hemen ogrenmede kullaniliyor (126): eski metni okuyan yenisini bir kez gorur, sonra bir daha sorulmaz."""
    await sayfa.page.add_init_script(f"if (!localStorage.getItem('n3_notice')) localStorage.setItem('n3_notice', '{eski}')")
    p = await sayfa.open("/")
    await p.locator("#notice-go").click()
    await expect(p.locator("#notice-go")).to_have_count(0)
    await p.reload()
    await expect(p.locator("#eq .eq-row").first).to_be_visible()
    await expect(p.locator("#notice-go")).to_have_count(0)
    await expect(p.locator("#notice")).to_be_hidden()


@onayli("aydinlatma-pencere")
async def test_aydinlatma_penceresi_kapatilinca_yeniden_acilir(sayfa):
    p = await sayfa.open("/panelim")
    d = p.get_by_role("dialog")
    await p.mouse.click(5, 5)      # pencerenin disina dokunmak kapatir
    await expect(d).to_have_count(0)
    await p.locator("#notice-open").click()
    await d.locator("#notice-go").click()
    await expect(p.locator("#panel .card").first).to_be_visible()
    await expect(p.locator("#notice")).to_be_hidden()


@onayli("aydinlatma-pencere", "giris-ilk-ziyaret")
async def test_giris_sayfasinda_pencere_yalniz_dugmeyle_acilir(sayfa):
    p = await sayfa.open(directory.path("Samsun", "İlkadım", isler.rehber_turu().key))
    d = p.get_by_role("dialog")
    await expect(d).to_have_count(0)
    await p.locator("#ssr [data-start]").first.click()
    await p.mouse.click(5, 5)      # pencerenin disina dokunmak kapatir
    await expect(d).to_have_count(0)
    await expect(p.locator("#ssr h1")).to_be_in_viewport()           # sayfa yerinde kalir
    await p.locator(".top .brand").click()                           # ana sayfaya gecen de pencereyi ana ekranda gorur
    await expect(d).to_have_count(1)
    await expect(p.locator("#ask-form")).to_be_visible()
    await p.go_back()
    await expect(d).to_have_count(0)
    await expect(p.locator("#ssr h1")).to_be_visible()


@onayli("giris-kabuk")
async def test_giris_sayfasi_uygulamanin_icinde(sayfa):
    t = isler.rehber_turu()
    for yol, konum in ((directory.path("Samsun", "İlkadım", t.key), True), (directory.country_path(t.key), False)):
        p = await _ana(sayfa, yol)
        yer = await p.evaluate("""() => { const y = (s) => document.querySelector(s).getBoundingClientRect();
          return { kutu: y('#ask-form').top, eq: y('#eq').bottom, sayfa: y('#ssr').top, ic: document.querySelector('#home').contains(document.querySelector('#ssr')) }; }""")
        assert yer["ic"] and yer["kutu"] < yer["eq"] <= yer["sayfa"], f"{yol}: sayfa uygulamanin ustune tasiyor {yer}"
        await expect(p.locator("#ask-form")).to_be_in_viewport()
        await expect(_satir(p, "Ne").locator(".chip.on")).to_have_text(capital(t.label))
        await _satir(p, "İşlem").locator(".chip").first.click()
        assert ("İlkadım" in await p.input_value("#ask-input")) == konum


@onayli("giris-isletmeler")
async def test_giris_sayfasinda_rehberdeki_isletme(sayfa):
    n = uuid4().int % 10 ** 7
    ad, tel = f"Deneme Usta {n}", f"+90555{n:07d}"
    isler.isletme_ekle("Sinop", "Gerze", ad, tel, "Liman Cad. 12")
    p = await _ana(sayfa, directory.path("Sinop", "Gerze", isler.rehber_turu().key))
    k = p.locator("#ssr li", has_text=ad).first
    await expect(k).to_be_visible()
    await expect(k.locator("a[href='tel:" + tel + "']")).to_be_visible()
    await expect(k).to_contain_text("Liman Cad. 12")


def _rehberde(ilce: str) -> tuple[str, str, str, str]:
    """Rehbere yeni bir isletme: (kimlik, ad, telefon, giris sayfasi)."""
    n = uuid4().int % 10 ** 7
    ad, tel = f"Deneme Usta {n}", f"+90555{n:07d}"
    return isler.isletme_ekle("Sinop", ilce, ad, tel, "Liman Cad. 12"), ad, tel, directory.path("Sinop", ilce, isler.rehber_turu().key)


async def _pencere(p, ad: str):
    # satirin dugme olmayan her yeri pencereyi acar: sag ust kosedeki ok
    k = p.locator("#ssr li[data-place]", has_text=ad).first
    await k.click(position={"x": (await k.bounding_box())["width"] - 20, "y": 20})
    w = p.get_by_role("dialog", name=ad)
    await expect(w.get_by_role("button", name="İşletme benim")).to_be_visible()
    return w


@onayli("giris-isletme-pencere")
async def test_rehberdeki_isletmeye_dokununca_onunla_is_baslar(sayfa):
    """Aydinlatma metnini okumamis ilk ziyaretci: pencere acilir; metin ancak is baslarken sorulur."""
    no, ad, _, yol = _rehberde("Ayancık")
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    for s in ("Rol", "İşlem", "Sonuç"):
        await expect(w.locator(".eq-row", has=p.locator(".eq-k", has_text=re.compile(f"^{s}$", re.I))).locator(".eq-v > *").first).to_be_visible()
    await expect(w.get_by_role("link", name="Ara")).to_be_visible()
    await sayfa.shot("pencere")
    await p.keyboard.press("Escape")
    await expect(w).to_have_count(0)
    w = await _pencere(p, ad)
    await w.locator(".eq-go").click()
    await p.locator("#notice-go").click()
    kart = p.locator("#home-say .kid").last
    await expect(kart).to_be_visible()
    await expect(p.locator("#home-say").get_by_text(ad).first).to_be_visible()
    iid = await kart.get_attribute("data-job")
    with psycopg.connect(isler.ADMIN) as c:
        assert c.execute("SELECT constraints ->> 'wanted_place' FROM core.intents WHERE id = %s", (iid,)).fetchone()[0] == no


async def test_listeden_secilen_isletmelere_birlikte_sorulur(sayfa):
    """Pencere acmadan: iki isletme isaretlenir, is ikisi basta ve secili olarak baslar. Satirdaki dugmeler pencereyi acmaz."""
    no, ad, tel, yol = _rehberde("Durağan")
    no2, ad2, _, _ = _rehberde("Durağan")
    p = await sayfa.open(yol)
    satir = lambda a: p.locator("#ssr li[data-place]", has_text=a)      # noqa: E731
    await expect(satir(ad).locator(f"a[href='tel:{tel}']")).to_be_visible()
    await expect(satir(ad).get_by_role("link", name="Yol tarifi")).to_be_visible()
    sor = p.locator("[data-ask-picked]")
    await expect(sor).to_be_hidden()
    for a in (ad, ad2):
        await satir(a).locator(".g-pick").click()
    await expect(p.get_by_role("dialog")).to_have_count(0)
    await expect(sor).to_contain_text("2")
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    await sayfa.shot("secili")
    await sor.click()
    await p.locator("#notice-go").click()
    kart = p.locator("#home-say .kid").last
    await expect(kart).to_be_visible()
    iid = await kart.get_attribute("data-job")
    with psycopg.connect(isler.ADMIN) as c:
        bir, oteki = c.execute("SELECT constraints ->> 'wanted_place', constraints -> 'wanted_more' FROM core.intents WHERE id = %s", (iid,)).fetchone()
    assert {bir, *oteki} == {no, no2}


async def test_bos_sayfada_ilk_isi_kisi_baslatir(sayfa):
    """Firmasi olmayan ilce: "Arıyorsan" tarafi is, "Sunuyorsan" tarafi sayfa kurulumu baslatir; konum ve tur hazirdir."""
    yol = directory.path("Ardahan", "Posof", isler.rehber_turu().key)
    for taraf, islem in (("Arıyorsan", False), ("Sunuyorsan", True)):
        p = await sayfa.open(yol)
        await p.locator(f"#ssr h2:text-is('{taraf}') ~ ul.starts").first.locator("a").first.click()
        if await p.locator("#notice-go").count():
            await p.locator("#notice-go").click()
        kart = p.locator("#home-say .kid").last
        await expect(kart).to_be_visible(timeout=15000)
        iid = await kart.get_attribute("data-job")
        with psycopg.connect(isler.ADMIN) as c:
            tur = c.execute("SELECT kind FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
        assert actions.is_setup(tur) == islem


async def test_bulundugum_ilce_acilir(sayfa):
    """Konum yalniz ilceyi bulmak icin sorulur; once kisa bilgilendirme gelir."""
    ctx = sayfa.page.context
    await ctx.grant_permissions(["geolocation"])
    await ctx.set_geolocation({"latitude": 41.33, "longitude": 36.27})
    p = await sayfa.open("/samsun")
    await p.locator("[data-locate]").click()
    await p.locator("#notice-go").click()
    await expect(p.locator("#ssr [role=status]")).to_contain_text("seçildi")
    await expect(p.locator("#ssr ul.links a").first).to_have_attribute("href", re.compile(r"^/samsun/[a-z0-9-]+/[a-z-]+$"))


@onayli("isletme-ustlen")
async def test_sahibi_isletmesini_uzerine_alir(sayfa):
    no, ad, tel, yol = _rehberde("Boyabat")
    p = await sayfa.open(yol)                           # ilk ziyaretci: kayit ayni pencerede, metinden sonra
    w = await _pencere(p, ad)
    await w.get_by_role("button", name="İşletme benim").click()
    await w.get_by_role("button", name=re.compile("üzerime al")).click()
    await p.locator("#notice-go").click()
    await expect(w.get_by_label("Cep numaran")).to_be_visible()
    await sayfa.shot("kayit")
    await p.keyboard.press("Escape")

    await sayfa.guest()                                 # numarasi listedekiyle ayni olan uye: hemen sahibi olur
    await isler.telefonu_dogrula(sayfa, tel)
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    await w.get_by_role("button", name="İşletme benim").click()
    await w.locator(".gw-step").get_by_role("button").first.click()
    await expect(p.frame_locator(".flow-box iframe").locator("#now form, #now .card").first).to_be_visible()
    await sayfa.shot("kurulum")
    await p.get_by_role("button", name="Pencereyi kapat").click()
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    await w.get_by_role("button", name="Rehberden gizle").click()
    await expect(w.get_by_role("button", name="Rehberde yeniden göster")).to_be_visible()
    await sayfa.shot("benim")
    p = await sayfa.open(yol)
    await expect(p.locator("#ssr li", has_text=ad)).to_have_count(0)


async def test_numarasi_farkli_olan_ekibe_basvurur(sayfa):
    _, ad, _, yol = _rehberde("Türkeli")
    await sayfa.guest()
    await isler.telefonu_dogrula(sayfa, f"+90506{uuid4().int % 10 ** 7:07d}")
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    await w.get_by_role("button", name="İşletme benim").click()
    await w.locator(".gw-step").get_by_role("button").first.click()
    await expect(w.get_by_role("button", name=re.compile("kod gönder"))).to_be_visible()
    await sayfa.shot("yollar")
    await w.get_by_role("button", name=re.compile("ekip")).click()
    await expect(w.locator(".gw-ref")).to_be_visible()
    await sayfa.shot("basvuru")


@onayli("isletme-puan")
async def test_tamamlanan_is_isletmeye_puan_birakir(sayfa, site):
    """Puan serbest kutudan degil, iki tarafin onayladigi isin sonucundan dogar; rehber satirinda ve pencerede gorunur."""
    no, ad, _, yol = _rehberde("Dikmen")
    await sayfa.guest()
    await isler.telefonu_dogrula(sayfa, f"+90506{uuid4().int % 10 ** 7:07d}")
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    await expect(w.get_by_role("button", name=re.compile("puan", re.I))).to_have_count(0)
    iid = await _finish(sayfa.api, no, usta=httpx.AsyncClient(base_url=site, trust_env=False))
    p = await sayfa.open(f"/is/{iid}")
    await p.get_by_role("button", name=re.compile(f"{ad} için puan")).click()
    await p.get_by_role("button", name="4 puan").click()
    await p.get_by_label("Not").fill("Temiz çalıştı")
    await sayfa.shot("puan")
    await p.get_by_role("button", name="Gönder", exact=True).click()
    # sohbette de "Teşekkürler" geçer; puan kaydedilince düğmenin yerine gelen yazı beklenir
    await expect(p.locator(".rv-box")).to_contain_text("Teşekkürler")
    p = await sayfa.open(yol)
    await expect(p.locator("#ssr li", has_text=ad)).to_contain_text("★")
    w = await _pencere(p, ad)
    await expect(w.get_by_text("Temiz çalıştı")).to_be_visible()
    await sayfa.shot("puanli")


def _randevulu(ilce: str) -> tuple[str, str, str, str]:
    n, t = uuid4().int % 10 ** 7, isler.randevulu_tur()
    ad, tel = f"Deneme Salon {n}", f"+90555{n:07d}"
    return isler.isletme_ekle("Sinop", ilce, ad, tel, "Liman Cad. 12", t), ad, tel, directory.path("Sinop", ilce, t.key)


@onayli("isletme-urun-hizmet")
async def test_isletmeden_urun_hizmet_ve_gun_istenir(sayfa):
    """Listesi olmayan isletme: turunde sik sunulanlar ve gun isaretlenir, is onlarla baslar, hazir mesaj onlari tasir;
    sahibine 'ekle' cagrisi iki pencerede de vardir."""
    no, ad, _, yol = _randevulu("Ayancık" if sayfa.size == "telefon" else "Erfelek")
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    hizmet = w.locator(".pa-items .chip").first
    adi = await hizmet.inner_text()
    await hizmet.click()
    await w.locator(".pa-days .chip").nth(2).click()
    await w.locator(".pa-part .chip").first.click()
    await sayfa.shot("secim")
    await expect(w.get_by_role("button", name=re.compile("hizmetlerimi ekle"))).to_be_visible()
    await w.locator(".eq-go").click()
    await p.locator("#notice-go").click()
    kart = p.locator("#home-say .kid").last
    await expect(p.locator("#home-say").get_by_text(ad).first).to_be_visible()
    iid = await kart.get_attribute("data-job")
    await p.wait_for_load_state("networkidle")
    p = await sayfa.open(f"/is/{iid}")
    with psycopg.connect(isler.ADMIN, autocommit=True) as c:
        assert adi in c.execute("SELECT constraints -> 'place_asks' -> %s ->> 'items' FROM core.intents WHERE id = %s", (no, iid)).fetchone()[0]
        c.execute("""UPDATE core.intents SET phase = 'pick_providers', constraints = (constraints - 'current_card_id')
                       || '{"place": {"city": "Sinop", "district": null, "by": "user"}}' WHERE id = %s""", (iid,))
    p = await sayfa.open(f"/is/{iid}")
    if await p.locator(".board-peek").is_visible():
        await p.locator(".board-peek").click()
    await p.locator("#board .local-row", has_text=ad).get_by_role("button", name=re.compile("incele")).click()
    w = p.get_by_role("dialog", name="Önerileri incele")
    wa = w.get_by_role("link", name=re.compile("WhatsApp"))
    await expect(w.locator(".pa-items .chip.on")).to_have_text([adi])
    await expect(w.locator(".pa-days .chip.on")).to_have_count(1)
    assert adi in unquote(await wa.get_attribute("href"))
    ikinci = w.locator(".pa-items .chip").nth(1)
    await ikinci.click()
    await expect(wa).to_have_attribute("href", re.compile(re.escape(quote(await ikinci.inner_text()))))
    await sayfa.shot("inceleme")
    await w.get_by_role("button", name=re.compile("hizmetlerimi ekle")).click()
    await expect(p.get_by_role("dialog", name=ad).locator(".gw-step")).to_be_visible()


@onayli("pencere-ayni-seyi-verenler")
async def test_yandaki_rehber_isletmesi_genisler_ve_secilir(sayfa):
    """Sayfasi olmayan isletme de sagda durur: fiyati yazilmamis diye gorunur, dokununca acilir, secince penceresi ona gecer."""
    ilce = "Boyabat" if sayfa.size == "telefon" else "Dikmen"
    _, ad, _, yol = _randevulu(ilce)
    _, obur, _, _ = _randevulu(ilce)
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    satir = w.locator(".sp").get_by_role("button", name=re.compile(obur))
    await expect(satir.get_by_text("Fiyatını yazmamış")).to_be_visible()
    await satir.click()
    await expect(w.locator(".sp").get_by_role("link", name="Ara")).to_be_visible()
    await sayfa.shot("rehberden")
    await w.locator(".sp").get_by_role("button", name="Bu işletmeyi seç").click()
    await expect(p.get_by_role("dialog", name=obur).locator(".eq-go")).to_be_visible()
    await expect(p.locator(".gw")).to_have_count(1)


@onayli("isletme-kendi-listesi", "inceleme-sayfasi-sagda", "pencere-ayni-seyi-verenler")
async def test_sayfasi_olan_isletmenin_kendi_listesi_ve_randevusu(sayfa):
    """Sahibi ustlenip sayfasini actiysa kendi urun, hizmet ve fiyatlari gorunur; randevu inceleme penceresinden istenir."""
    from tests.test_booking_db import SETUP

    no, ad, tel, yol = _randevulu("Durağan" if sayfa.size == "telefon" else "Saraydüzü")
    await sayfa.guest()
    await isler.telefonu_dogrula(sayfa, tel)
    r = await sayfa.api.post(f"/v1/guide/{no}/claim", json={})
    assert r.json()["status"] == "active", r.text
    r = await sayfa.api.post(f"/v1/jobs/{r.json()['job']}/booking", json={"setup": {**SETUP, "business_name": ad}, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    hizmet = SETUP["services"][0]["name"]

    obur, ilce = f"Deneme Komşu {uuid4().hex[:6]}", "Durağan" if sayfa.size == "telefon" else "Saraydüzü"
    isler.yayinda(obur, isler.randevulu_tur(), "Sinop", ilce, sunulan=[{"name": hizmet, "price_try": 350}])

    sayfa.api.cookies.clear()
    await sayfa.guest()                                                          # baska biri
    p = await sayfa.open(yol)
    w = await _pencere(p, ad)
    await expect(w.locator(".offerings").get_by_text(hizmet).first).to_be_visible()
    await expect(w.get_by_role("link", name="Randevu al")).to_be_visible()
    # Sagda ayni hizmeti verenler ve fiyatlari; dokununca ve "Sayfasını aç" denince ayri pencere acilmaz, sag taraf genisler
    yan = w.locator(".sp")
    satir = yan.get_by_role("button", name=re.compile(obur))
    await expect(satir.get_by_text("350 TL")).to_be_visible()
    await sayfa.shot("rehber")
    if sayfa.size == "telefon":
        kutu, ust, alt = [await x.bounding_box() for x in (w, w.locator(".gw-left"), yan)]
        assert alt["y"] >= ust["y"] + ust["height"] - 1 and min(ust["width"], alt["width"]) > kutu["width"] * .9, (kutu, ust, alt)
    await satir.click()
    await expect(yan.locator("[data-block=header]").get_by_text(obur).first).to_be_visible()
    await yan.get_by_role("button", name="‹ Geri").click()
    await w.get_by_role("link", name="Sayfasını aç").click()
    await expect(yan.locator("[data-block=header]").get_by_text(ad).first).to_be_visible()
    await expect(p.locator(".flow-box")).to_have_count(0)
    if sayfa.size != "telefon":
        await expect(w.get_by_role("button", name="Müşterisiyim")).to_be_visible()
    await p.wait_for_timeout(300)
    await sayfa.shot("rehber-genis")
    await yan.get_by_role("button", name="‹ Geri").click()
    await expect(satir).to_be_visible()
    await w.get_by_role("button", name="İşletme benim").click()      # sahibine baskalari gosterilmez
    await expect(yan).to_be_hidden()
    cumle = next(x["text"] for x in directory.starts(isler.randevulu_tur(), "Sinop", None) if x["journey"] == "booking")
    x = (await sayfa.api.post("/v1/chat", json={"message": cumle})).json()
    iid = x["intent_id"]
    assert iid, x
    r = await sayfa.api.post(f"/v1/jobs/{iid}/wanted", json={"place": no})
    assert r.status_code == 200, (cumle, r.text)
    with psycopg.connect(isler.ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET phase = 'pick_providers', constraints = constraints - 'current_card_id' WHERE id = %s", (iid,))
    p = await sayfa.open(f"/is/{iid}")
    if await p.locator(".board-peek").is_visible():
        await p.locator(".board-peek").click()
    await p.locator("#board .local-row", has_text=ad).get_by_role("button", name=re.compile("incele")).click()
    w = p.get_by_role("dialog", name="Önerileri incele")
    await expect(w.locator("[data-block=offerings]").get_by_text(hizmet).first).to_be_visible()
    await expect(w.get_by_role("button", name=re.compile("hizmetlerimi ekle"))).to_have_count(0)
    form = w.locator("[data-block=booking]")
    await form.locator(".chip", has_text=hizmet).first.click()
    while not await form.locator(".slot").first.is_visible() and await form.get_by_role("button", name="İleri").is_enabled():
        await form.get_by_role("button", name="İleri").click()
        await p.wait_for_timeout(700)
    await expect(form.locator(".slot").first).to_be_visible()
    await sayfa.shot("randevu")
    # "Sayfasını aç": sayfanin butunu sagda acilir, liste solda durur; geri donunce secilenler yerindedir
    sag = w.locator(".sp")
    await w.locator(".rv-view").get_by_role("link", name="Sayfasını aç").click()
    await expect(sag.locator("[data-block=header]").get_by_text(ad).first).to_be_visible()
    await expect(p.locator(".flow-box")).to_have_count(0)
    if sayfa.size != "telefon":
        await expect(form.locator(".slot").first).to_be_visible()      # randevu solda durur
    await p.wait_for_timeout(300)
    await sayfa.shot("sayfa-sagda")
    await sag.get_by_role("button", name="‹ Geri").click()
    await expect(form.locator(".slot").first).to_be_visible()


async def test_sol_taraf_arsivi_beklemez(sayfa):
    """Sol liste kendi istegiyle dolar: Arsiv sayisi gelmese de isler gorunur; acilista is listesi bir kez istenir."""
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    assert r.status_code == 200, r.text
    p, bekleyen, istek = sayfa.page, [], []
    p.on("request", lambda x: istek.append(x.url) if x.url.endswith(("/v1/jobs", "/v1/jobs?ilk=1")) else None)

    async def tut(route):
        bekleyen.append(route)
    await p.route("**/v1/jobs?archived=true", tut)
    await p.goto(str(sayfa.api.base_url).rstrip("/") + "/", wait_until="load")
    await expect(p.locator(f"#rail-list a[href='/is/{r.json()['intent_id']}']")).to_have_count(1)
    assert bekleyen and len(istek) == 1, istek
    for x in bekleyen:   # sayi sonradan gelince eklenir
        await x.fulfill(json={"jobs": [{}, {}]})
    await expect(p.locator("#board-jobs summary", has_text="Taslakta kalan · 2")).to_have_count(1)


async def test_is_listesi_gelmezse_sol_taraf_soyler_ve_yeniden_dener(sayfa):
    """Bos sol taraf "isin yok" sanilmasin: beklerken ve hata olunca yazar; dugme listeyi getirir."""
    bozuk = True

    async def cevap(route):
        if bozuk:
            await asyncio.sleep(3)
            await route.fulfill(status=503, content_type="application/json", body="{}")
        else:
            await route.continue_()

    await sayfa.guest()
    await sayfa.page.route(re.compile(r"/v1/jobs(\?ilk=1)?$"), cevap)
    p = sayfa.page
    await p.goto(str(sayfa.api.base_url).rstrip("/") + "/", wait_until="commit")
    liste = p.locator("#rail-list")
    await expect(liste).to_contain_text("İşlerin geliyor")
    await expect(liste).to_contain_text("gelmedi")
    if sayfa.size == "telefon":
        await p.locator("#rail-toggle").click()
    await sayfa.shot("gelmedi")
    bozuk = False
    await liste.get_by_role("button", name="Yeniden dene").click()
    await expect(p.locator("#rail-roles .rrole").first).to_be_visible()
    await expect(liste).to_contain_text("Henüz işin yok")
    sayfa.errors.clear()      # 503 bu denemenin kendisi


async def test_denklem_role_ve_secime_gore_degisir(sayfa):
    """Satirlar sabit degil: rol degisince Ne ve Islem o role gore gelir, secim obur satiri daraltir, sonuca dokunmak islemi
    secer, cumle kalibi olmayan islem de baslar, Kim satirindaki kurum acilir."""
    p = await _ana(sayfa)
    d = (await sayfa.api.get("/v1/equation")).json()
    adi = {x["key"]: x["label"] for x in d["all_types"]} | {x["key"]: x["label"] for x in d["journeys"]}
    kendi = [t for t in d["all_types"] if t["journeys"]]
    a, b = kendi[:4], kendi[4:8]
    ozgur = next(x for x in d["journeys"] if x["key"] in d["free"] and not x["tpl"] and x["results"])
    rol = next(k["label"] for s in d["roles"] for k in s["kids"])
    cift = lambda ts: [{"type": t["key"], "journey": t["journeys"][0], "by": "people"} for t in ts]      # noqa: E731

    async def ver(r):
        await r.fulfill(json={"pairs": [*cift(b), {"type": b[0]["key"], "journey": ozgur["key"], "by": "model"}] if "ad=" in r.request.url else cift(a)})
    await p.route("**/v1/equation/live*", ver)
    await p.reload()
    ne, islem = _satir(p, "Ne"), _satir(p, "İşlem")
    for t in a:
        await expect(ne.get_by_role("button", name=adi[t["key"]], exact=True)).to_be_visible()
    await expect(ne.get_by_role("button", name=adi[b[0]["key"]], exact=True)).to_have_count(0)
    await sayfa.shot("denklem-kisisel")
    await _satir(p, "Rol").get_by_role("button", name=re.compile("Rol seç")).click()
    await _satir(p, "Rol").get_by_role("button", name=d["roles"][0]["label"], exact=True).click()
    await _satir(p, "Rol").get_by_role("button", name=rol, exact=True).click()
    for t in b:
        await expect(ne.get_by_role("button", name=adi[t["key"]], exact=True)).to_be_visible()
    await expect(ne.get_by_role("button", name=adi[a[0]["key"]], exact=True)).to_have_count(0)
    await sayfa.shot("denklem-baska-rol")
    await ne.get_by_role("button", name="Hepsi", exact=True).click()                    # sozlugun tamami bir dokunus otede
    await expect(ne.get_by_role("button", name=d["types"][-1]["label"], exact=True)).to_be_visible()
    await ne.get_by_role("button", name="Daha az", exact=True).click()
    await _satir(p, "Sonuç").get_by_role("button", name=ozgur["results"][0], exact=True).click()
    await expect(islem.locator(".chip.on")).to_have_text(ozgur["label"])
    await ne.get_by_role("button", name=adi[b[0]["key"]], exact=True).click()
    await sayfa.shot("denklem-secili")
    await _satir(p, "Kim").get_by_role("button", name=next(x["label"] for x in d["actors"] if x["org"]), exact=True).click()
    await expect(_satir(p, "Kim").get_by_role("button", name=re.compile("ekle$"))).to_be_visible()
    await _satir(p, "Kim").get_by_role("button", name="Geri", exact=True).click()
    assert ozgur["label"].split()[-1] in await p.input_value("#ask-input")
    async with p.expect_response(re.compile("/v1/chat$")) as r:                        # onceden dugme hicbir sey yapmiyordu
        await p.locator("#eq .eq-go").click()
    assert (await r.value).status == 200
