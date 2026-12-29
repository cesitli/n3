"""Ekran goruntulu geri bildirim (128): is penceresinden bildirilir, resim gorunur ve gider, sonuc ana ekrana doner."""
import asyncio
import re

import psycopg
from playwright.async_api import expect

from app import feedback
from tests.ekran.conftest import ADMIN


def _q(sql, *a):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, a)
        return cur.fetchone() if cur.description else None


async def _boya(p) -> tuple[int, int, bool]:
    """Onizlemedeki resim: olcusu ve icinin bos olmadigi (tek renk degil)."""
    return await p.evaluate("""async () => { const im = document.querySelector('.fb-shot img'); await im.decode();
        const c = document.createElement('canvas'); c.width = im.naturalWidth; c.height = im.naturalHeight; const g = c.getContext('2d');
        g.drawImage(im, 0, 0); const d = g.getImageData(0, 0, c.width, c.height).data, s = new Set();
        for (let i = 0; i < d.length; i += 4 * 97) s.add((d[i] >> 5) + '-' + (d[i+1] >> 5) + '-' + (d[i+2] >> 5));
        return [im.naturalWidth, im.naturalHeight, s.size > 4]; }""")


async def test_gordugu_ekrani_bildirir_ve_sonucu_gorur(sayfa):
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", "Evimi boyatmak istiyorum")
    await p.keyboard.press("Enter")
    pencere = p.frame_locator(".flow-box iframe")
    await expect(pencere.locator("form.card").first).to_be_visible()
    await pencere.locator("#job .fb-l a").click()              # pencerenin icinden: ustteki sayfa sorar, resme pencere de girer
    kutu = p.get_by_role("dialog", name="Geri bildirim")
    await expect(kutu.locator(".fb-shot img")).to_be_visible()
    en, boy, dolu = await _boya(p)
    assert dolu and abs(en / boy - p.viewport_size["width"] / p.viewport_size["height"]) < 0.02
    await sayfa.shot("geri-bildirim")
    await kutu.get_by_role("button", name="Gönder").click()
    await expect(kutu.get_by_text(re.compile("neden seç"))).to_be_visible()
    await kutu.get_by_role("button", name="Not ekle").click()
    await kutu.locator("textarea").fill("Deneme bildirimi")
    nedenler = list(feedback.book()["kinds"].values())[:2]                     # birden cok neden secilir
    for n in nedenler:
        await kutu.locator(".chips").get_by_text(n["label"], exact=True).click()
    await kutu.get_by_role("button", name="Gönder").click()
    await expect(kutu.get_by_text(re.compile("ulaştı"))).to_be_visible()
    fid, resim, iid, secilen = _q("SELECT id, shot IS NOT NULL, context ->> 'intent_id', kinds FROM core.feedback WHERE note = 'Deneme bildirimi' ORDER BY created_at DESC LIMIT 1")
    assert resim and iid and secilen == [n["key"] for n in nedenler]
    son = next(iter(feedback.book()["results"]))
    _q("UPDATE core.feedback SET result = %s, answer = 'Baktık, düzelttik.', decided_at = now() WHERE id = %s", son, fid)
    p = await sayfa.open("/")
    await expect(p.locator(".fb-res").get_by_text("Baktık, düzelttik.")).to_be_visible()
    async with p.expect_response(re.compile("/seen$")):
        await p.locator(".fb-res").get_by_role("button", name="Tamam").click()
    p = await sayfa.open("/")
    await expect(p.locator("#ask-input")).to_be_visible()
    await p.wait_for_load_state("networkidle")
    await expect(p.locator(".fb-res")).to_have_count(0)


async def test_kisisel_kutular_resimde_kapali_ve_resim_cikarilabilir(sayfa):
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.evaluate("""() => { const i = document.createElement('input'); i.type = 'tel'; i.value = '05321112233'; document.querySelector('#home').prepend(i);
        const old = XMLSerializer.prototype.serializeToString; window.__svg = ''; XMLSerializer.prototype.serializeToString = function (n) { const s = old.call(this, n); window.__svg += s; return s; }; }""")
    await p.evaluate("() => { N3Feedback(); }")      # soz pencere kapaninca tutulur: beklenmez
    kutu = p.get_by_role("dialog", name="Geri bildirim")
    await expect(kutu.locator(".fb-shot img")).to_be_visible()
    svg = await p.evaluate("window.__svg")
    assert "05321112233" not in svg and "•••••" in svg
    await kutu.get_by_role("button", name="Resmi çıkar").click()
    await expect(kutu.locator(".fb-shot img")).to_have_count(0)
    await expect(kutu.get_by_role("button", name="Resim ekle")).to_be_visible()
    await kutu.get_by_role("button", name="Vazgeç").click()
    await expect(kutu).to_have_count(0)


async def test_ise_uyan_yeni_kayit_ana_ekranda_haber_olur(sayfa):
    """Suren ise sonradan gelen karsilik (129): ana ekranda gorunur, bakinca kaydi acilir ve bir daha cikmaz."""
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", "Evimi boyatmak istiyorum")
    await p.keyboard.press("Enter")
    await expect(p.frame_locator(".flow-box iframe").locator("form.card").first).to_be_visible()
    iid, ben = _q("SELECT id, owner_id FROM core.intents ORDER BY created_at DESC LIMIT 1")
    lid = _q("""WITH o AS (INSERT INTO core.nodes (id, owner_id, kind, name) SELECT u, u, 'person', 'Usta' FROM (SELECT gen_random_uuid() AS u) x RETURNING id)
        INSERT INTO core.nodes (owner_id, kind, name, status, visibility, city, attributes)
        SELECT id, 'listing', 'Haber denemesi boyacısı', 'active', 'public', 'Van', jsonb_build_object('side', 'supply', 'topic', 'boya', 'expires_at', now() + interval '5 days') FROM o RETURNING id""")[0]
    _q("INSERT INTO core.job_matches (intent_id, listing_id, owner_id, fits, text_hash) VALUES (%s, %s, %s, true, 'x')", iid, lid, ben)
    _q("INSERT INTO core.job_news (intent_id, listing_id, owner_id) VALUES (%s, %s, %s)", iid, lid, ben)
    p = await sayfa.open("/")
    haber = p.locator(".hn")
    await expect(haber.get_by_text("Haber denemesi boyacısı")).to_be_visible()
    await sayfa.shot("yeni-kayit-haberi")
    async with p.expect_response(re.compile("/news/seen$")):
        await haber.get_by_text("Haber denemesi boyacısı").click()
    await expect(p.get_by_role("dialog", name="Önerileri incele").locator(".rv-view").get_by_text("Haber denemesi boyacısı").first).to_be_visible()
    await _bildirilir(p, p.locator(".rv-view").locator('a[href="/?bildir=1"]'))      # inceleme penceresinden de bildirilir
    await expect(p.locator(".rv-box")).to_be_visible()
    p = await sayfa.open("/")
    await expect(p.locator("#ask-input")).to_be_visible()
    await p.wait_for_load_state("networkidle")
    await expect(p.locator(".hn")).to_have_count(0)
    _q("UPDATE core.nodes SET status = 'archived' WHERE id = %s", lid)      # sonraki denemelerin aramasina karismasin


async def _bildirilir(p, baglanti):
    """Baglanti pencereyi acar, o anki ekranin resmi hazirdir; vazgecince alttaki yerinde kalir."""
    await baglanti.click()
    kutu = p.get_by_role("dialog", name="Geri bildirim")
    await expect(kutu.locator(".fb-shot img")).to_be_visible()
    await kutu.locator(".chips button").first.click()                       # ustte ve dokunulabilir
    await kutu.get_by_role("button", name="Vazgeç").click()
    await expect(kutu).to_have_count(0)


async def test_her_sayfa_ve_pencereden_bildirilir(sayfa):
    await sayfa.guest()
    bag = 'a[href="/?bildir=1"]'
    p = await sayfa.open("/panelim")
    await _bildirilir(p, p.locator(f"#panel:not([hidden]) + .fb-l {bag}"))
    p = await sayfa.open("/yonetim")                                         # telefon sorulur: kucuk pencereden bildirilir, pencere kapanmaz
    pencere = p.locator(".pv-box").first
    await _bildirilir(p, pencere.locator(bag))
    await expect(pencere).to_be_visible()


async def test_yonetim_beklerken_ve_bozulunca_bos_kalmaz(sayfa):
    await sayfa.guest()
    p = await sayfa.open("/")
    kapi = asyncio.Event()

    async def bozuk(r):
        await kapi.wait()
        await r.fulfill(json={"roles": ["trust"], "reports": [None]})             # cizilemeyen yanit
    await p.route("**/v1/admin", bozuk)
    await p.goto(p.url.rstrip("/") + "/yonetim")
    yazi = "(() => { const s = getComputedStyle(document.querySelector('#panel'), '::after'); return s.opacity === '1' && s.content.length > 4; })()"
    for _ in range(40):
        if await p.evaluate(yazi):
            break
        await asyncio.sleep(.1)
    assert await p.evaluate(yazi)
    await sayfa.shot("yonetim-beklerken")
    kapi.set()
    await expect(p.locator("#panel").get_by_text("açılamadı")).to_be_visible()
    await sayfa.shot("yonetim-acilamadi")
    sayfa.errors.clear()                                                     # hata bilerek cikarildi
    await p.locator("#panel").get_by_role("button", name="Bildir").click()
    await expect(p.get_by_role("dialog", name="Geri bildirim")).to_be_visible()


async def test_sohbeti_olmayan_sayfanin_kendi_resmi_gider(sayfa):
    await sayfa.guest()
    p = await sayfa.open("/hakkimizda")
    await p.locator('.site-foot a[href="/?bildir=1"]').click()
    kutu = p.get_by_role("dialog", name="Geri bildirim")
    await expect(kutu.locator(".fb-shot img")).to_be_visible()
    await kutu.locator(".chips button").first.click()
    await kutu.get_by_role("button", name="Gönder").click()
    await expect(kutu.get_by_text(re.compile("ulaştı"))).to_be_visible()
    assert _q("SELECT context ->> 'page', shot IS NOT NULL FROM core.feedback ORDER BY created_at DESC LIMIT 1") == ("/hakkimizda", True)
    assert await p.evaluate("!localStorage.getItem('n3_bildirim_resim')")


async def test_teklif_baglantisindan_yeni_sekmede_bildirilir(sayfa):
    """Teklif sayfasindaki yazilanlar kaybolmaz: bildirim yeni sekmede acilir; baglantinin anahtari kayda girmez."""
    await sayfa.guest()
    p = await sayfa.open("/")
    anahtar = "a" * 43
    await p.goto(p.url.rstrip("/") + "/q/" + anahtar)
    async with p.context.expect_page() as yeni:
        await p.locator(".log-foot a").click()
    y = await yeni.value
    kutu = y.get_by_role("dialog", name="Geri bildirim")
    await expect(kutu.locator(".fb-shot img")).to_be_visible()
    await kutu.locator(".chips button").first.click()
    await kutu.get_by_role("button", name="Gönder").click()
    await expect(kutu.get_by_text(re.compile("ulaştı"))).to_be_visible()
    yol, resim = _q("SELECT context ->> 'page', shot IS NOT NULL FROM core.feedback ORDER BY created_at DESC LIMIT 1")
    assert resim and yol.startswith("/q/") and anahtar not in yol and p.url.endswith(anahtar)
