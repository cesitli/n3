"""Araclar ayri sayfa degildir (docs/Onayli-Ekranlar.md): Kredim, Stok, Defter ... sohbetin icinde vekilin cevabi olarak acilir."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
from playwright.async_api import expect

from tests.ekran.conftest import NOTICE
from tests.ekran.isler import ADMIN
from tests.ekran.test_araclar import ARACLAR, isletme, uye_yap
from tests.onayli import onayli

KUTU = "#ask-form textarea"


async def _yaz(p, metin: str) -> None:
    await p.fill(KUTU, metin)
    await p.keyboard.press("Enter")
    await expect(p.locator("#home-say .bubble.me").last).to_have_text(metin)
    await expect(p.locator("#ask-go")).to_be_enabled()


@onayli("arac-sohbette")
async def test_her_arac_sohbetin_icinde_acilir(sayfa):
    """Adresiyle de acilsa her aracta yazma kutusu ekranda durur ve yazilan ayni yerde cevaplanir."""
    w = await isletme(sayfa)
    await uye_yap(sayfa, w["is"])
    for yol in ARACLAR:
        p = await sayfa.open(yol)
        await expect(p.locator("#home-say #panel h1, #home-say #panel h2, #home-say #panel h3").first, yol).to_be_visible()
        await expect(p.locator(KUTU), yol).to_be_in_viewport()
        assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), f"{yol} yana tasiyor"
        await sayfa.shot("arac-" + yol.strip("/"))
    await _yaz(p, "merhaba")
    await expect(p.locator("#home-say > #panel")).to_be_attached()       # arac konusmada yerinde
    assert await p.locator("#home-say > .bubble.sys").last.is_visible()


@onayli("arac-sohbette")
async def test_menuden_acilan_arac_konusmayi_silmez(sayfa):
    w = await isletme(sayfa)
    await uye_yap(sayfa, w["is"])
    p = await sayfa.open("/")
    await _yaz(p, "merhaba")
    for yol in ("/stok", "/gelir-gider"):
        if sayfa.size == "telefon":
            await p.locator("#rail-toggle").click()
        await p.locator(f"#rail-tools a[href='{yol}']").click()
        await expect(p.locator("#home-say > .bubble.me").first).to_have_text("merhaba")
        await expect(p.locator("#home-say > #panel h1")).to_be_in_viewport()
        await expect(p.locator(KUTU)).to_be_in_viewport()
        await sayfa.shot("menuden" + yol.replace("/", "-"))
    await p.locator("#home-say > button", has_text=re.compile("Stok")).click()      # onceki arac tek dokunusla geri gelir
    await expect(p.locator("#home-say > #panel").get_by_text("Ana depo").first).to_be_visible()
    await _yaz(p, "işlerim")
    await expect(p.locator("#home-say > .bubble.me").first).to_have_text("merhaba")
    await p.go_back()
    await p.go_back()
    await p.go_back()
    await expect(p.locator("#home")).to_be_visible()
    await expect(p.locator("#home-say > .bubble.me").first).to_have_text("merhaba")


@onayli("kredi-sohbette")
async def test_kredi_yazinca_sohbette_acilir_ve_istenen_bolum_gelir(sayfa):
    """Fatura, harcama ve yukleme icin baska sayfaya gidilmez; yarim kalan odeme formu soru sorunca bozulmaz."""
    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, iid)
    p = await sayfa.open("/")
    await _yaz(p, "faturalarım")
    kredi = p.locator("#home-say .kredi").last
    await expect(kredi.get_by_role("button", name="Faturalarım")).to_have_attribute("aria-pressed", "true")
    await expect(kredi.get_by_text("Bakiye")).to_be_visible()
    assert not p.url.endswith("/kredim")
    await kredi.get_by_role("button", name="Neye harcandı?").click()
    await expect(kredi.get_by_text("Henüz hareket yok.")).to_be_visible()
    pol = "FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default'"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        st, at = c.execute(f"SELECT status, attributes {pol}").fetchone()
        c.execute("SET ROLE n3_admin")
        c.execute(f"""UPDATE core.nodes SET status = 'active', attributes = attributes || '{{"version": 1}}' WHERE id = (SELECT id {pol})""")
    try:
        await _yaz(p, "kredi yükle")
        kredi = p.locator("#home-say .kredi").last
        ad = kredi.get_by_label("Fatura adı")
        await ad.fill("Deneme Kişi")
        await sayfa.shot("kredi-yukle")
        await _yaz(p, "merhaba")
        await expect(ad).to_have_value("Deneme Kişi")
        await expect(kredi.locator(".pay-step .chip").first).to_be_visible()
        # Disaridan gelis: fiyatlar sayfasinin paketi secili, odeme donusunun sonucu yazili acilir
        p = await sayfa.open("/kredim?paket=50000")
        await expect(p.locator("#panel .pay-step .chip.on").first).to_have_text(re.compile("500"))
        p = await sayfa.open("/kredim?odeme=dogrulanamadi")
        await expect(p.locator("#panel").get_by_text("henüz doğrulanamadı")).to_be_visible()
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            c.execute(f"UPDATE core.nodes SET status = %s, attributes = %s::jsonb WHERE id = (SELECT id {pol})", (st, json.dumps(at)))


@onayli("arac-sohbette")
async def test_sohbetten_yapilan_her_degisiklik_onayda_calisir(sayfa):
    """Vekilin hazirladigi plan onaylaninca gercekten yapilir ("bugün 450 lira elektrik ödedim") ve acik ekranda gorunur."""
    from app.assistant import actions
    w = await isletme(sayfa)
    with psycopg.connect(ADMIN) as c:
        ben = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (w["is"],)).fetchone()[0]
    adimlar = [("cashbook.add", {"kind": "expense", "amount": "450", "category": "Elektrik"}), ("stock.move", {"item": "Şampuan", "kind": "waste", "qty": 1}),
               ("order.set_stock", {"item": "Şampuan", "stock": 9}), ("promo.set", {"promo": "Yılbaşı", "action": "pause"}),
               ("promo.add", {"value": 15, "unit": "percent", "items": None, "days": 5, "title": None}),
               ("hrm.leave_add", {"who": "isletme", "start": None, "days": 1, "kind": None}), ("workorder.status", {"order": "1", "status": "in_progress"}),
               ("package.use", {"customer": "Fatma", "note": None}), ("crm.note", {"customer": "Ayşe", "note": "Sabah arayalım", "days": 2})]
    assert {a for a, _ in adimlar} | {"page.unpublish"} == set(actions.WRITE)
    sahip = dict(sayfa.api.cookies)      # musteri defteri baskasinin siparisiyle dolar
    sayfa.api.cookies.clear()
    await sayfa.api.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": NOTICE})
    r = await sayfa.api.post(f"/v1/listings/{w['kayit']}/order", json={
        "items": [{"name": "Şampuan", "qty": 1}], "delivery": "pickup", "name": "Ayşe", "phone": "0532 111 22 33", "consent": True})
    assert r.status_code == 200, r.text
    sayfa.api.cookies.clear()
    for k, v in sahip.items():
        sayfa.api.cookies.set(k, v)
    for ad, arg in adimlar:
        if ad == "hrm.leave_add":
            arg["start"] = datetime.now(ZoneInfo("Europe/Istanbul")).date().isoformat()      # sunucu Turkiye gunune bakar
        async with await psycopg.AsyncConnection.connect(ADMIN, row_factory=psycopg.rows.dict_row) as c:
            await c.execute("SET ROLE n3_app")
            await c.execute("SELECT set_config('app.owner_id', %s, false)", (str(ben),))
            o = await actions.handle(c, ben, await actions.owner_pages(c, ben), [{"action": ad, "args": arg}])
        plan = next((b for b in o.blocks if b["type"] == "plan"), None)
        assert plan, f"{ad}: {o.reply}"
        r = await sayfa.api.post(f"/v1/assistant/plans/{plan['plan_id']}", json={"accept": True})
        assert r.status_code == 200, f"{ad}: {r.text}"
    p = await sayfa.open("/gelir-gider")
    await expect(p.locator("#panel").get_by_text(re.compile("Gider: 1.700,50")).first).to_be_visible()
