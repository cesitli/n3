"""Ekran goruntulu geri bildirim (128): is penceresinden bildirilir, resim gorunur ve gider, sonuc ana ekrana doner."""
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
