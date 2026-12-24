"""Islerin sonuca giden yolu: teklif ve secim, plan, sohbetten gezinme, kapanan is (docs/Onayli-Ekranlar.md)."""
import re
from uuid import uuid4

import psycopg
from playwright.async_api import expect

from app import directory
from tests.ekran import isler
from tests.ekran.test_araclar import isletme, musteri
from tests.onayli import onayli
from tests.test_rooms_db import _job

KIMLIK = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}")


@onayli("teklif-usta", "teklif-secim")
async def test_usta_teklif_verir_musteri_secer(sayfa, site):
    await sayfa.guest()
    iid, (token,) = await _job(sayfa.api)
    u = await musteri(sayfa, site)
    await u.goto(f"{site}/q/{token}", wait_until="networkidle")
    await u.locator("input[inputmode=decimal], input[inputmode=numeric], input[type=number]").first.fill("1250")
    await u.locator("form, .card, main").get_by_role("button", name="Bugün").first.click()
    await u.get_by_role("button", name=re.compile("Teklifi gönder")).click()
    await expect(u.get_by_text("1.250 TL").first).to_be_visible()

    p = await sayfa.open(f"/is/{iid}")
    sec = p.get_by_role("button", name=re.compile("^Ahmet Usta ile devam"))
    await expect(p.locator("#now").get_by_text("1.250 TL").first).to_be_visible()
    await expect(p.locator("#now").get_by_text("Konuşmalar")).to_be_visible()
    await sec.click()
    await expect(p.locator("#now").get_by_text(re.compile("Ahmet Usta ile devam ediyorsun")).first).to_be_visible()
    p = await sayfa.open(f"/is/{iid}")
    await expect(p.locator("main").get_by_text(re.compile("Ahmet Usta · 1.250 TL")).first).to_be_visible()
    await expect(p.get_by_role("button", name=re.compile("teklifi birlikte seçelim"))).to_have_count(0)
    assert not KIMLIK.search(await p.locator("#job").inner_text()), "ekranda kayit kimligi gorunuyor"


@onayli("plan-oylama")
async def test_plan_baglantisina_kayitsiz_yanit_verilir(sayfa, site):
    await sayfa.guest()
    r = (await sayfa.api.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})).json()
    iid, card = r["intent_id"], r["card"]
    while "Özet" not in card["title"]:
        c = card["components"][0]
        val = ["a", "b"] if c["type"] == "multi_select" else "a"
        r = await sayfa.api.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "submit", "answers": {c["id"]: {"value": val}}})
        card = r.json()["card"]
    r = await sayfa.api.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm", "answers": {"ok": {"value": True}}})
    u = await musteri(sayfa, site)
    await u.goto(r.json()["result"]["poll"]["url"], wait_until="networkidle")
    await u.get_by_role("button", name=re.compile("^Restoran")).click()
    await u.get_by_role("button", name="Katılıyorum", exact=True).click()
    p = await sayfa.open(f"/is/{iid}")
    await expect(p.locator("#now").get_by_text(re.compile("1 katılıyor")).first).to_be_visible()
    await expect(p.locator("#now").get_by_role("button", name="Sonucu kesinleştir")).to_be_visible()


@onayli("ana-oneri", "ana-gezinme", "is-sonuclandi")
async def test_ana_ekran_islere_uyani_onerir_ve_sohbetle_gezilir(sayfa):
    await isletme(sayfa)          # baska birinin yayindaki, kampanyali sayfasi
    sayfa.api.cookies.clear()
    await sayfa.guest()
    r = await sayfa.api.post("/v1/chat", json={"message": "Saç kesimi yaptırmak istiyorum"})
    iid = r.json()["intent_id"]
    p = await sayfa.open("/")
    await expect(p.locator("#home").get_by_text(re.compile("Kampanya")).first).to_be_visible()
    await p.locator("#home textarea").first.fill("faturalarım")
    await p.keyboard.press("Enter")
    await expect(p.locator("#home a[href='/kredim'], #home button", has_text=re.compile("Kredim")).first).to_be_visible()
    assert (await sayfa.api.post(f"/v1/jobs/{iid}/close")).status_code == 200
    p = await sayfa.open(f"/is/{iid}")
    await expect(p.locator("#now").get_by_text("Vazgeçtim").first).to_be_visible()
    await expect(p.get_by_role("button", name="Benzer bir iş başlat")).to_be_visible()


async def test_oneriler_pencerede_ve_sohbette_gorunur(sayfa):
    """Yakindaki isletmeler ilk sorudan baslayarak pencerede, pencere kapaninca sohbette, yayin adiminda yine pencerede."""
    no = f"{uuid4().int % 10 ** 7:07d}"      # telefonu ayni olan isletme listede bir kez gorunur
    ad = f"Deneme İşletme {no}"
    isler.isletme_ekle("Sinop", "Erfelek", ad, f"+90555{no}", "Liman Cad. 3")
    await sayfa.guest()
    p = await sayfa.open("/")
    cumle = next(iter(directory.sentences(isler.rehber_turu()).values()))
    await p.fill("#ask-input", cumle)
    await p.keyboard.press("Enter")
    pencere = p.frame_locator(".flow-box iframe")
    oneri = pencere.locator("#now .finds")
    await expect(pencere.locator("form.card").first).to_be_visible()
    await expect(oneri.locator(".local")).to_be_visible()      # yer bilinmiyor: once yer istenir
    iid = await p.locator("#home-say .kid").last.get_attribute("data-job")
    assert (await sayfa.api.post(f"/v1/jobs/{iid}/place", json={"city": "Sinop", "district": "Erfelek"})).status_code == 200
    await p.get_by_role("button", name="Pencereyi kapat").click()
    await expect(p.locator("#home-say .finds").get_by_text(ad)).to_be_visible()
    await p.locator("#home-say .kid").last.click()
    await expect(oneri.get_by_text(ad)).to_be_visible()
    await expect(pencere.locator("form.card").first).to_be_in_viewport()      # oneriler soruyu ekrandan itmez
    await sayfa.shot("pencere")
    await p.get_by_role("button", name="Pencereyi kapat").click()
    with psycopg.connect(isler.ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET phase = 'pick_providers', constraints = constraints - 'current_card_id' WHERE id = %s", (iid,))
    await p.locator("#home-say .kid").last.click()
    await expect(oneri.get_by_text(ad)).to_be_visible()
    await expect(oneri.get_by_role("button", name=re.compile("teklif bağlantısı hazırla"))).to_be_visible()
    await p.get_by_role("button", name="Pencereyi kapat").click()
    p = await sayfa.open("/")
    await expect(p.locator("#home-sugg").get_by_text(ad)).to_be_visible()


async def test_onceki_isin_yeri_sorulmadan_kullanilmaz(sayfa):
    """Yayin adiminda yer bu is icin soylenmediyse sorulur: onceki isin yeri hazir gelir, onaylanmadan isletme secilmez."""
    no = f"{uuid4().int % 10 ** 7:07d}"      # telefonu ayni olan isletme listede bir kez gorunur
    ad = f"Deneme İşletme {no}"
    isler.isletme_ekle("Sinop", "Durağan", ad, f"+90555{no}", "Çarşı 5")
    await sayfa.guest()
    cumle = next(iter(directory.sentences(isler.rehber_turu()).values()))
    eski = (await sayfa.api.post("/v1/chat", json={"message": cumle})).json()["intent_id"]
    assert (await sayfa.api.post(f"/v1/jobs/{eski}/place", json={"city": "Sinop", "district": "Durağan"})).status_code == 200
    with psycopg.connect(isler.ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET state = 'closed' WHERE id = %s", (eski,))
        p = await sayfa.open("/")
        await p.fill("#ask-input", cumle)
        await p.keyboard.press("Enter")
        await expect(p.frame_locator(".flow-box iframe").locator("form.card").first).to_be_visible()
        iid = await p.locator("#home-say .kid").last.get_attribute("data-job")
        assert iid != eski
        await p.get_by_role("button", name="Pencereyi kapat").click()
        c.execute("UPDATE core.intents SET phase = 'pick_providers', constraints = constraints - 'current_card_id' WHERE id = %s", (iid,))
    await p.locator("#home-say .kid").last.click()
    yerel = p.frame_locator(".flow-box iframe").locator("#now .local")
    evet = yerel.get_by_role("button", name=re.compile("^Evet"))
    await expect(yerel.get_by_text(ad)).to_be_visible()
    await expect(yerel.get_by_role("button", name="Konumu değiştir")).to_be_visible()
    await expect(yerel.get_by_role("checkbox")).to_have_count(0)
    await evet.scroll_into_view_if_needed()
    await sayfa.shot("yer-sorusu")
    await evet.click()
    await expect(yerel.get_by_role("checkbox", name=ad)).to_be_visible()
    await expect(yerel.get_by_role("button", name=re.compile("teklif bağlantısı hazırla"))).to_be_visible()
    with psycopg.connect(isler.ADMIN) as c:
        assert c.execute("SELECT constraints #>> '{place,district}' FROM core.intents WHERE id = %s", (iid,)).fetchone()[0] == "Durağan"


async def test_ana_ekran_onerileri_butun_isleri_kapsar(sayfa):
    """Oneriler tek satirda durur, altindaki denklemi itmez; hepsi acilabilir, onerisi olmayan is adiyla yazar."""
    no = uuid4().int % 10 ** 7
    for i in range(5):
        isler.isletme_ekle("Sinop", "Dikmen", f"Deneme Öneri {no} {i}", f"+90555{(no + i) % 10 ** 7:07d}", "Çarşı Cad. 5")
    await sayfa.guest()
    cumle = next(iter(directory.sentences(isler.rehber_turu()).values()))
    for m in (cumle, "Evimi satmak istiyorum", cumle):
        iid = (await sayfa.api.post("/v1/chat", json={"message": m, "new": True})).json()["intent_id"]
        assert (await sayfa.api.post(f"/v1/jobs/{iid}/place", json={"city": "Sinop", "district": "Dikmen"})).status_code == 200
    p = await sayfa.open("/")
    kutu = p.locator("#home-sugg")
    kart = kutu.locator(".hs-card")
    await expect(kart.nth(3)).to_be_attached()
    ust = await kart.evaluate_all("l => l.map((x) => Math.round(x.getBoundingClientRect().top))")
    assert len(set(ust)) == 1, "oneriler tek satirda degil"
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "sayfa yana tasiyor"
    await expect(kutu.get_by_role("link", name="Evimi satmak istiyorum")).to_be_visible()
    await sayfa.shot("tek-satir")
    await kutu.get_by_role("button", name="Hepsini göster").click()
    assert await kart.evaluate_all("l => l.every((x) => x.getBoundingClientRect().right <= innerWidth)"), "acilinca kart disarida kaliyor"
