"""Islerin sonuca giden yolu: teklif ve secim, plan, sohbetten gezinme, kapanan is (docs/Onayli-Ekranlar.md)."""
import re
from uuid import uuid4

import psycopg
from playwright.async_api import expect

from app import directory
from tests.ekran import isler
from tests.ekran.test_araclar import isletme, musteri, uye_yap
from tests.onayli import onayli
from tests.test_booking_db import SETUP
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
    await expect(p.locator("#home .kredi").get_by_role("button", name="Faturalarım")).to_have_attribute("aria-pressed", "true")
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


@onayli("ana-oneri-is")
async def test_ana_ekran_onerileri_butun_isleri_kapsar(sayfa):
    """Oneriler yana kaymadan alti kartlik bir alanda durur; hepsi acilabilir, onerisi olmayan is adiyla yazar, her isin sekmesi vardir."""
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
    assert await kart.count() <= 6
    icinde = "l => l.every((x) => { const r = x.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; })"
    assert await kart.evaluate_all(icinde), "kart ekranin disinda: kaydirmak gerekiyor"
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "sayfa yana tasiyor"
    await expect(kutu.get_by_role("link", name="Evimi satmak istiyorum")).to_be_visible()
    await sayfa.shot("hepsi")
    if await kutu.get_by_role("button", name="Hepsini göster").count():
        await kutu.get_by_role("button", name="Hepsini göster").click()
        assert await kart.evaluate_all(icinde), "acilinca kart disarida kaliyor"
    # Isin sekmesi: o isin kayitlari; onerisi olmayan isinkinde ne yapilacagi yazar
    sekme = kutu.get_by_role("tab")
    await sekme.nth(1).click()
    await expect(sekme.nth(1)).to_have_attribute("aria-selected", "true")
    await expect(kart.first).to_be_visible()
    assert 1 <= await kart.count() <= 6 and await kart.evaluate_all(icinde)
    if await kutu.get_by_role("button", name=re.compile(r"^\+\d+ iş")).count():
        await kutu.get_by_role("button", name=re.compile(r"^\+\d+ iş")).click()
    await kutu.get_by_role("tab", name="Evimi satmak istiyorum").click()
    await expect(kutu.get_by_role("link", name="İşi aç")).to_be_visible()


@onayli("is-inceleme")
async def test_oneriler_pencerede_incelenir_ve_teklife_eklenir(sayfa):
    """Is ekraninda en cok 10 kayit; her biri pencerede incelenir (adres, telefon, yol tarifi, hazir mesaj). Penceredeki
    secim paneldekiyle aynidir, teklif baglantisi pencereden de hazirlanir."""
    no = uuid4().int % 10 ** 7
    ilce = "Saraydüzü" if sayfa.size == "telefon" else "Dikmen"     # iki boy ayni veritabaninda: kayitlari karismasin
    for i in range(12):
        isler.isletme_ekle("Sinop", ilce, f"Deneme Usta {no} {i:02}", f"+90555{(no + i) % 10 ** 7:07d}", f"Çarşı Cad. {i}")
    await sayfa.guest()
    cumle = next(iter(directory.sentences(isler.rehber_turu()).values()))
    iid = (await sayfa.api.post("/v1/chat", json={"message": cumle})).json()["intent_id"]
    assert (await sayfa.api.post(f"/v1/jobs/{iid}/place", json={"city": "Sinop", "district": ilce})).status_code == 200
    # Ana ekrandaki karta dokununca ayni pencere acilir
    p = await sayfa.open("/")
    await p.locator("#home-sugg .hs-card", has_text=str(no)).first.click()
    pencere = p.get_by_role("dialog", name="Önerileri incele")
    await expect(pencere.get_by_role("link", name="Yol tarifi")).to_be_visible()
    await p.keyboard.press("Escape")
    await expect(pencere).to_have_count(0)

    with psycopg.connect(isler.ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET phase = 'pick_providers', constraints = constraints - 'current_card_id' WHERE id = %s", (iid,))
    p = await sayfa.open(f"/is/{iid}")
    if await p.locator(".board-peek").is_visible():
        await p.locator(".board-peek").click()
    satir = p.locator("#board .local-row")
    await expect(satir.first).to_be_visible()
    assert await satir.count() == 10
    await sayfa.shot("panel")
    ad = await satir.nth(6).locator("b").inner_text()
    await expect(satir.nth(6).get_by_role("checkbox")).not_to_be_checked()
    await satir.nth(0).get_by_role("checkbox").uncheck()
    await satir.nth(6).get_by_role("button", name=re.compile("incele")).click()
    pencere = p.get_by_role("dialog", name="Önerileri incele")
    await expect(pencere.get_by_role("heading", name=ad)).to_be_visible()
    await expect(pencere.get_by_text("Çarşı Cad.").first).to_be_visible()
    assert (await pencere.get_by_role("link", name="Ara", exact=True).get_attribute("href")).startswith("tel:+90")
    assert (await pencere.get_by_role("link", name=re.compile("WhatsApp")).get_attribute("href")).startswith("https://wa.me/90")
    await sayfa.shot("pencere")
    await pencere.get_by_role("button", name=re.compile("Teklif istenecekler")).click()
    await expect(satir.nth(6).get_by_role("checkbox")).to_be_checked()
    await pencere.get_by_role("button", name="Sonraki kayıt").click()
    await expect(pencere.get_by_role("heading", name=ad)).to_have_count(0)
    await pencere.get_by_role("button", name=re.compile("^Seçilenlere")).click()
    # Hazir baglantilar en ustte acik durur; yayin kutusu sonradan gelse de katlanmaz
    await expect(p.get_by_role("heading", name="Talebini yayınla")).to_be_visible()
    await expect(p.locator("#now").get_by_role("link", name=re.compile(ad))).to_be_visible()
    await expect(p.locator("#now .links a").first).to_be_in_viewport()


@onayli("inceleme-sayfasi-sagda", "pencere-ayni-seyi-verenler")
async def test_incelemede_kaydin_sayfasi_sagda(sayfa):
    """Inceleme penceresinde kaydin sayfasi sagda butun olarak gorunur: paylasma, sikayet, tam sayfa. "Tam sayfa" denince
    hicbir pencere sayfanin ustunde kalmaz; isin penceresindeyken de ayni."""
    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    ad, benzer, tur = f"Pencere denemesi {uuid4().hex[:6]}", f"Pencere benzeri {uuid4().hex[:6]}", isler.rehber_turu()
    lid = isler.yayinda(ad, tur, "Van", "Edremit")
    isler.yayinda(benzer, tur, "Van", "Edremit", tutar="1.250 TL")
    with psycopg.connect(isler.ADMIN, autocommit=True) as c:
        ben = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
        c.execute("INSERT INTO core.job_matches (intent_id, listing_id, owner_id, fits, text_hash) VALUES (%s, %s, %s, true, 'x')", (iid, lid, ben))
        c.execute("INSERT INTO core.job_news (intent_id, listing_id, owner_id) VALUES (%s, %s, %s)", (iid, lid, ben))
    p = await sayfa.open("/")
    await p.locator(".hn").get_by_text(ad).click()
    inceleme = p.locator(".rv-box")
    sag = inceleme.locator(".rv-view")
    await expect(sag.get_by_text(ad).first).to_be_visible()
    await expect(sag.get_by_role("link", name=re.compile("WhatsApp"))).to_have_attribute("href", re.compile(r"^https://wa\.me/\?text="))
    for d in ("Bağlantıyı kopyala", "Bu sayfayı şikayet et"):
        await expect(sag.get_by_role("button", name=d)).to_be_visible()
    if sayfa.size != "telefon":
        await expect(inceleme.locator(".rv-list")).to_be_visible()
    assert await sag.evaluate("(v) => v.scrollWidth <= v.clientWidth + 1"), "sag taraf yana tasiyor"
    # Benzerleri ve fiyatlari en sagda; dokununca orasi genisler, soldaki kayit yerinde durur
    en_sag = inceleme.locator(".sp")
    satir = en_sag.get_by_role("button", name=re.compile(benzer))
    await expect(satir.get_by_text("1.250 TL")).to_be_visible()
    await sayfa.shot("sagda")
    if sayfa.size == "telefon":      # yan yana sigmaz: benzerler kaydin altina iner, ikisi de tam genislikte
        kutu, ust, alt = [await x.bounding_box() for x in (inceleme, sag, en_sag)]
        assert alt["y"] >= ust["y"] + ust["height"] - 1 and min(ust["width"], alt["width"]) > kutu["width"] * .9, (kutu, ust, alt)
    dar = (await en_sag.bounding_box())["width"]
    await satir.click()
    await expect(en_sag.locator("[data-block=header]").get_by_text(benzer).first).to_be_visible()
    if sayfa.size != "telefon":
        await expect(sag.get_by_text(ad).first).to_be_visible()
        await p.wait_for_timeout(300)
        assert (await en_sag.bounding_box())["width"] > dar * 1.3
    await sayfa.shot("genis")
    await en_sag.get_by_role("button", name="‹ Geri").click()
    await expect(satir).to_be_visible()
    await sag.get_by_role("link", name="Tam sayfa").click()
    await expect(p.locator(".rv-box, .flow-box")).to_have_count(0)
    await expect(p.locator("#job").get_by_text(ad).first).to_be_visible()
    p = await sayfa.open(f"/?islem={iid}")
    ic = p.frame_locator(".flow-box iframe:not([hidden])")
    await ic.get_by_role("button", name=re.compile(f"^{ad}: incele")).first.click()
    await ic.locator(".rv-view").get_by_role("link", name="Tam sayfa").click()
    await expect(ic.locator("#job").get_by_text(ad).first).to_be_visible()
    await expect(ic.locator(".rv-box")).to_have_count(0)


@onayli("rol-degisince-orta")
async def test_rol_degisince_ortadaki_kayit_da_degisir(sayfa):
    """Bir kayit acikken sol listeden baska rol secilir: ortada eski rolun kaydi kalmaz, o rolun ana ekrani acilir."""
    await sayfa.guest()
    x = await isler.yayin_adimi(sayfa, urun=False)
    lid = await isler.yayinla(sayfa, x["id"])
    diger = (await sayfa.api.post("/v1/chat", json={"message": "İşletmem için sayfa kurmak istiyorum"})).json()["intent_id"]
    rol = next(j for j in (await sayfa.api.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == diger)
    p = await sayfa.open(f"/is/{lid}")
    assert not re.search(r"\d{4}-\d{2}-\d{2} tarihine", await p.locator("#job").inner_text())

    async def sec(ad):
        if await p.locator("#rail-toggle").is_visible():
            await p.locator("#rail-toggle").click()
        await p.locator("#rail-roles").get_by_role("button", name=re.compile(f"^{ad}")).click()

    await sayfa.shot("once")
    await sec(rol["role"])
    await expect(p.locator("#home")).to_be_visible()
    await expect(p.locator("#job")).to_be_hidden()
    assert f"rol={rol['role_key']}" in p.url
    await expect(p.locator("#rail-list a[href='/is/" + diger + "']")).to_have_count(1)
    await sayfa.shot("sonra")
    await p.go_back()                                                   # geri tusu kayda doner
    await expect(p.locator("#job")).to_be_visible()
    await sec("Tümü")                                                   # Tumu butun rolleri kapsar: kayit yerinde kalir
    await expect(p.locator("#job")).to_be_visible()


@onayli("ana-rol-icerik")
async def test_ana_ekran_secili_rolun_icerigini_gosterir(sayfa):
    """Oneriler ve denklemdeki rol, soldan secilen rolundur; Tumu'nde butun rollerin isleri bir aradadir."""
    no, ilce = uuid4().int % 10 ** 7, "Türkeli" if sayfa.size == "telefon" else "Durağan"
    isler.isletme_ekle("Sinop", ilce, f"Deneme Rol {no}", f"+90555{no:07d}", "Çarşı Cad. 5")
    await sayfa.guest()
    cumle = next(iter(directory.sentences(isler.rehber_turu()).values()))
    kisisel = (await sayfa.api.post("/v1/chat", json={"message": cumle, "new": True})).json()["intent_id"]
    assert (await sayfa.api.post(f"/v1/jobs/{kisisel}/place", json={"city": "Sinop", "district": ilce})).status_code == 200
    diger = (await sayfa.api.post("/v1/chat", json={"message": "İşletmem için sayfa kurmak istiyorum", "new": True})).json()["intent_id"]
    rol = next(j for j in (await sayfa.api.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == diger)
    p = await sayfa.open("/")
    kart = p.locator("#home-sugg .hs-card", has_text=f"Deneme Rol {no}")
    satir = p.locator("#eq .eq-row").nth(1)

    async def sec(ad):
        if await p.locator("#rail-toggle").is_visible():
            await p.locator("#rail-toggle").click()
        await p.locator("#rail-roles").get_by_role("button", name=re.compile(f"^{ad}")).click()

    await sec("Kişisel")
    await expect(kart).to_be_visible()
    await expect(satir.locator(".chip.on")).to_have_text("Kişisel")
    await sayfa.shot("kisisel")
    await sec(rol["role"])
    await expect(kart).to_have_count(0)
    await expect(p.locator("#home-sugg")).not_to_contain_text("bakıyorum")
    await expect(satir.locator(".chip.on")).to_have_text(rol["role"])
    await sayfa.shot("diger")
    await sec("Tümü")
    await expect(kart).to_be_visible()
    await expect(p.locator("#home-sugg").get_by_role("tab")).to_have_count(3)      # Hepsi ve iki rolun isleri
    await sec("Kişisel")
    await expect(kart).to_be_visible()


@onayli("ana-rol-icerik")
async def test_hizli_isler_sayfanin_rolunde_cikar(sayfa):
    await isletme(sayfa)
    is_ = next(j for j in (await sayfa.api.get("/v1/jobs")).json()["jobs"] if j["role_key"] != "personal")
    p = await sayfa.open(f"/?rol={is_['role_key']}")
    await expect(p.locator("#starters .chip").first).to_be_visible()
    await sayfa.shot("isletme")
    if await p.locator("#rail-toggle").is_visible():
        await p.locator("#rail-toggle").click()
    await p.locator("#rail-roles").get_by_role("button", name=re.compile("^Kişisel")).click()
    await expect(p.locator("#starters .chip")).to_have_count(0)


@onayli("rol-ayrinti")
async def test_rol_secilince_sagda_ayrintilari_acilir(sayfa):
    """Orta o role gecer, sagda rolun sayfasi, isleri, araclari, meslegi durur; ici bos arac da oradan bulunur ve acilir."""
    await isletme(sayfa)
    is_ = next(j for j in (await sayfa.api.get("/v1/jobs")).json()["jobs"] if j["role_key"] != "personal")
    p = await sayfa.open("/")
    pano = p.locator("#board-role")
    telefon = await p.locator("#rail-toggle").is_visible()

    async def sec(ad):
        if telefon:
            await p.locator("#rail-toggle").click()
        await p.locator("#rail-roles").get_by_role("button", name=re.compile(f"^{ad}")).click()

    await sec(is_["role"])
    await expect(p.locator("#home")).to_be_visible()
    if telefon:      # ana ekranin ustu kapanmaz; ayrintilar sol kenardaki dugmesinden acilir
        await expect(pano).to_be_hidden()
        await p.locator("#rail-toggle").click()
        await p.get_by_role("button", name=re.compile("^Rolün ayrıntıları")).click()
    await expect(pano).to_be_visible()
    await expect(pano.get_by_role("heading", name=is_["role"], exact=True)).to_be_visible()
    await expect(pano.get_by_role("button", name=re.compile("^Sayfam ·"))).to_be_visible()
    await expect(pano.locator(f"a[href='/is/{is_['intent_id']}']")).to_be_visible()
    await expect(pano.locator("a[href='/stok']")).to_be_visible()
    await pano.get_by_role("button", name="Bu rol benim").click()      # sohbetten taninan rolu kisi onaylar, meslegi acilir
    await expect(pano.get_by_text("Meslek kolu:")).to_be_visible()
    await expect(pano.locator("a.more[href='/one-cikar'], a.rtool[href='/one-cikar']")).to_be_visible()
    await sayfa.shot("isletme-rolu")
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1")
    await p.locator("#board-close").click()
    await expect(pano).to_be_hidden()
    await sec("Kişisel")                                          # kapatan kisiye kendiliginden acilmaz, dugmesiyle acilir
    await expect(pano).to_be_hidden()
    if telefon:
        await p.locator("#rail-toggle").click()
    await p.get_by_role("button", name=re.compile("^Rolün ayrıntıları")).click()
    await expect(pano.get_by_role("heading", name="Kişisel", exact=True)).to_be_visible()
    await expect(pano.get_by_role("button", name=re.compile("Sayfanı kur"))).to_be_visible()
    await expect(pano.locator("a[href='/stok']")).to_have_count(0)      # araclar sayfasi olan rolun icindedir


@onayli("arac-bulunur")
async def test_ici_bos_arac_da_menude_bulunur(sayfa):
    """Yeni sayfa acan isletme, daha hic kaydi yokken is emri, paket ve deftere menuden ulasir ve ilk kaydini acabilir."""
    await sayfa.guest()
    jid = (await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await sayfa.api.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    await uye_yap(sayfa, jid)
    p = await sayfa.open("/")
    if await p.locator("#rail-toggle").is_visible():
        await p.locator("#rail-toggle").click()
    await p.locator("#rail-tools summary", has_text="Diğer araçlar").click()
    for yol in ("/is-emirleri", "/paketler", "/gelir-gider", "/musteriler"):
        await expect(p.locator(f"#rail-tools a.more[href='{yol}']")).to_be_visible()
    await expect(p.locator("#rail-tools a[href='/stok']")).to_have_count(0)      # siparis almayan sayfaya stok onerilmez
    await sayfa.shot("menu")
    await p.locator("#rail-tools a.more[href='/is-emirleri']").click()
    await expect(p.locator("#panel h1")).to_have_text("İş emirleri")
    await expect(p.locator("#panel").get_by_role("button", name=re.compile("iş (ekle|aç|emri)|kaydet", re.I)).first).to_be_visible()
    await sayfa.shot("is-emirleri")
