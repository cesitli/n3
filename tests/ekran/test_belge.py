"""Mesleki belge ekranda (138, docs/Onayli-Ekranlar.md): kisi sohbette belgesini yazar, yonetici onaylar, isaret sayfada gorunur;
belgesi dogrulanmadan yayinlanamayan meslekte sayfa onayi bekler. Meslek adi denemede de katalogdan gelir."""
import re

import psycopg
from playwright.async_api import expect

from app import catalog
from tests.ekran.isler import ADMIN
from tests.ekran.test_araclar import musteri, uye_yap
from tests.ekran.test_araclar_sohbette import _yaz
from tests.test_booking_db import SETUP

CHECKED = next(t for t in catalog.current().types.values() if t.license.get("check"))


async def _sigar(p):
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "Sayfa yana tasiyor"


async def _karar(sayfa, gerekce, dugme):
    """Ayni hesap yonetici de oldugu icin karari kendi ekranindan verir."""
    p = await sayfa.open("/yonetim")
    bolum = p.locator("#panel .card.group", has_text="Belge no").first
    await expect(bolum).to_be_visible()
    await sayfa.shot("yonetici")
    await bolum.get_by_label(re.compile("^Gerekçe")).fill(gerekce)
    await bolum.get_by_role("button", name=dugme, exact=True).click()
    await expect(bolum.get_by_role("button", name=dugme, exact=True)).to_have_count(0)
    return p


async def test_belge_sohbette_yazilir_onaylaninca_sayfada_gorunur(sayfa):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DELETE FROM core.licenses")
    await sayfa.guest()
    jid = (await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    lid = (await sayfa.api.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})).json()["listing_id"]
    await uye_yap(sayfa, jid, "trust")
    p = await sayfa.open("/")
    await _yaz(p, "belgemi onaylat")
    kart = p.locator("#home-say .belge").last
    await kart.get_by_role("button", name="Belge ekle").click()
    await kart.get_by_role("group", name="Sayfalarının mesleği").get_by_role("button").first.click()
    await expect(kart.get_by_label("Mesleğin")).not_to_have_value("")
    await kart.get_by_label("Belgenin adı", exact=True).fill("Ustalık belgesi")
    await kart.get_by_label("Belge ya da sicil numarası").fill("TR-55 1234")
    await kart.get_by_label("Belgeyi veren kurum").fill("Mesleki Eğitim Merkezi")
    await kart.get_by_role("button", name="Kontrole gönder").click()
    await expect(kart.locator(".say .err, .bubble.err").first).to_be_visible()      # onay kutusu isaretlenmeden gitmez
    await kart.get_by_role("checkbox").check()
    await sayfa.shot("form")
    await kart.get_by_role("button", name="Kontrole gönder").click()
    await expect(kart.get_by_text("Kontrol ediliyor")).to_be_visible()
    await _sigar(p)
    await sayfa.shot("bekliyor")

    await _karar(sayfa, "Kurumun kaydında görüldü", "Onayla")
    p = await sayfa.open("/")
    haber = p.locator("#home-news")
    await expect(haber).to_contain_text("Ustalık belgesi")
    await sayfa.shot("haber")
    await haber.get_by_role("button").click()
    await expect(p.locator("#home-say .belge").last.get_by_text("Onaylandı")).to_be_visible()
    await expect(haber).to_be_hidden()
    m = await musteri(sayfa, None)
    await m.goto(str(sayfa.api.base_url).rstrip("/") + f"/is/{lid}")
    await expect(m.get_by_text("Belgesi kontrol edildi").first).to_be_visible()
    await expect(m.get_by_text("TR-55 1234")).to_have_count(0)      # numara baskasina gorunmez
    if klasor := sayfa.__dict__.get("dir"):
        await m.screenshot(path=f"{klasor}/musteri.png")


async def test_kanunun_istedigi_belge_kontrol_edilmeden_sayfa_yayinlanmaz(sayfa):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DELETE FROM core.licenses")
    await sayfa.guest()
    jid = (await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    kur = {**SETUP, "business_type": CHECKED.key, "business_name": "Örnek Ofis", "license_no": "5500123"}
    assert (await sayfa.api.post(f"/v1/jobs/{jid}/booking", json={"setup": {**kur, "license_no": None}})).status_code == 200
    p = await sayfa.open(f"/is/{jid}")
    form = p.locator(".bk-form")
    no = form.get_by_label(CHECKED.license["label"])
    await form.locator(".bk-bar").first.click()
    await expect(no).to_be_visible()
    await no.fill("5500123")
    await sayfa.shot("numara")
    await form.locator(".bk-bar").last.click()
    sart = form.locator(".bk-terms input[type=checkbox]")
    if await sart.count():
        await sart.check()
    await form.get_by_role("button", name="Kaydet ve yayınla").click()
    await expect(form.get_by_text("Sayfanı kaydettim").first).to_be_visible()
    await _sigar(p)
    await sayfa.shot("bekliyor")
    r = (await sayfa.api.get(f"/v1/jobs/{jid}/booking")).json()
    assert not r["published"] and r["license"]["state"] == "pending"
