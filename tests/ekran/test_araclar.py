"""Isletme araclari, panel ve yonetim (docs/Onayli-Ekranlar.md): her ekran acilir ve dolu kaydi gosterir."""
import re

import psycopg
from playwright.async_api import expect

from tests.ekran.conftest import NOTICE
from tests.ekran.isler import ADMIN
from tests.onayli import onayli
from tests.test_booking_db import SETUP

AD = SETUP["business_name"]
KURULUM = {**SETUP, "capabilities": ["booking", "order", "quote"],
           "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}, {"name": "Şampuan", "price_try": 150, "stock": 2}]}
# Ekran -> orada gorunmesi gereken, denemenin kendi kaydettigi bilgi (bossa: baslik yeter)
ARACLAR = {"/stok": ["Şampuan", "Ana depo"], "/is-emirleri": ["Koltuk tamiri"], "/paketler": ["Beş seans", "Fatma"],
           "/gelir-gider": ["Kira", "1.250,50"], "/kampanyalar": ["Yılbaşı"], "/izinler": [], "/musteriler": ["Ayşe"],
           "/belgeler": [], "/kredim": [], "/one-cikar": [], "/panelim": []}


async def isletme(e) -> dict:
    """Yayinda sayfasi ve araclarinda en az bir kaydi olan isletme."""
    await e.guest()

    async def post(yol, **body):
        r = await e.api.post(yol, json=body)
        assert r.status_code == 200, f"{yol}: {r.text}"
        return r.json()

    jid = (await post("/v1/chat", message="Kuaför salonum için randevu vereceğim"))["intent_id"]
    lid = (await post(f"/v1/jobs/{jid}/booking", setup=KURULUM, publish=True, accept_terms=True))["listing_id"]
    depo = (await post("/v1/stock/depots", name="Ana depo"))["id"]
    await post(f"/v1/stock/depots/{depo}/moves", item="Boya", kind="restock", qty=4)
    await post("/v1/workorders", title="Koltuk tamiri", customer_name="Mehmet", lines=[{"name": "İşçilik", "unit_price": "500"}])
    plan = (await post("/v1/packages/plans", name="Beş seans", uses=5, days=30, price="800"))["id"]
    await post("/v1/packages", plan_id=plan, customer_name="Fatma")
    await post("/v1/cashbook/entries", kind="expense", amount="1.250,50", category="Kira")
    await post("/v1/promos", listing_id=lid, title="Yılbaşı", kind="percent", value=20, days=7)
    return {"is": jid, "kayit": lid}


async def uye_yap(e, intent_id: str, *yetki: str) -> None:
    """Telefonu dogrulanmis uye (SMS adimi burada denenmez); istenirse yonetici."""
    with psycopg.connect(ADMIN, autocommit=True) as c:
        me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (intent_id,)).fetchone()[0]
        c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', sha256(%s::text::bytea), now())",
                  (me, str(me)))
        c.execute("""UPDATE core.nodes SET attributes = attributes || '{"guest": false}' WHERE id = %s""", (me,))
        if yetki:
            c.execute("SELECT core.admin_grant(%s, %s)", (me, list(yetki)))


async def musteri(e, site):
    """Baska bir ziyaretci: aydinlatma metnini okumus, kendi oturumuyla."""
    ctx = await e.page.context.browser.new_context(locale="tr-TR", viewport=e.page.viewport_size)
    p = await ctx.new_page()
    p.on("pageerror", lambda x: e.errors.append(f"betik hatasi: {x}"))
    p.on("response", lambda r: e.errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
    return p


async def _gez(e, yollar: dict) -> None:
    for yol, beklenen in yollar.items():
        p = await e.open(yol)
        await expect(p.locator("#panel h1, #panel h2, #panel h3").first).to_be_visible()
        for b in beklenen:
            await expect(p.locator("#panel").get_by_text(re.compile(re.escape(b))).first, f"{yol}: {b}").to_be_visible()
        assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), f"{yol} yana tasiyor"
        await e.shot(yol.strip("/").replace("/", "-"))


@onayli("arac-ekranlari", "arac-listesi")
async def test_araclar_dolu_kaydi_gosterir(sayfa):
    w = await isletme(sayfa)
    lid = w["kayit"]
    sahip = dict(sayfa.api.cookies)   # siparisi baska biri birakir: musteri defteri dolar
    sayfa.api.cookies.clear()
    r = await sayfa.api.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": NOTICE})
    assert r.status_code == 200, r.text
    r = await sayfa.api.post(f"/v1/listings/{lid}/order", json={
        "items": [{"name": "Şampuan", "qty": 1}], "delivery": "pickup", "name": "Ayşe", "phone": "0532 111 22 33", "consent": True})
    assert r.status_code == 200, r.text
    sayfa.api.cookies.clear()
    for k, v in sahip.items():
        sayfa.api.cookies.set(k, v)
    await uye_yap(sayfa, w["is"])
    await _gez(sayfa, ARACLAR)
    if sayfa.size == "telefon":   # sol kenar cekmecede
        await sayfa.page.locator("#rail-toggle").click()
    for yol in ("/stok", "/gelir-gider", "/kampanyalar"):
        await expect(sayfa.page.locator(f"#rail-tools a[href='{yol}']")).to_be_visible()


@onayli("yonetim-ekranlari")
async def test_yonetim_ekranlari_acilir(sayfa):
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    await uye_yap(sayfa, r.json()["intent_id"], "owner", "finance", "catalog", "trust")
    await _gez(sayfa, {"/yonetim": [], "/yonetim/ayarlar": [], "/yonetim/sablonlar": []})


@onayli("sayfa-kurulum")
async def test_ad_yazip_ileri_demek_tek_dokunusta_ilerler(sayfa):
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    p = await sayfa.open(f"/is/{r.json()['intent_id']}")
    ad = p.locator(".bk-step input").first
    await ad.click()
    await ad.press_sequentially(AD, delay=15)
    kutu = await p.get_by_role("button", name="İleri").bounding_box()
    await p.mouse.move(kutu["x"] + kutu["width"] / 2, kutu["y"] + kutu["height"] / 2)
    await p.mouse.down()
    await p.wait_for_timeout(90)    # gercek dokunusta parmak bir an basili kalir
    await p.mouse.up()
    await expect(p.locator(".bk-bar").nth(1)).to_have_attribute("aria-current", "step")


async def test_araclar_sohbette_gorunur_kampanya_oradan_durur(sayfa):
    """Aracın adını yazınca bugünkü hâli sohbete gelir; kampanya aynı yerde duraklatılır, sayfasına gitmek gerekmez."""
    await isletme(sayfa)
    p = await sayfa.open("/")
    for soz, gorunen in (("stoğum", "Şampuan"), ("iş emirlerim", "Koltuk tamiri"), ("kampanyalarım", "%20 indirim")):
        await p.locator("#ask-input").fill(soz)
        await p.locator("#ask-input").press("Enter")
        await expect(p.locator("#home")).to_contain_text(gorunen, timeout=15000)
    kart = p.locator(".promo", has_text="Yılbaşı")
    await kart.get_by_role("button", name="Duraklat", exact=True).click()
    await expect(kart).to_contain_text("Duraklatıldı")
    await sayfa.shot("kampanya")
    await kart.get_by_role("button", name="Sürdür", exact=True).click()
    await expect(kart).to_contain_text("Yayında")
    assert p.url.endswith("/")
