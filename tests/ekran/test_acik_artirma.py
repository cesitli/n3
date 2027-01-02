"""Acik artirma bastan sona (140): satici kosullari yazip yayinlar, ziyaretci teklif verir, sure bitince kazanan belli olur ve
iki taraf onaylayinca is kapanir."""
import json
import random
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import psycopg
from playwright.async_api import expect

from app import actions, catalog
from tests.ekran import isler
from tests.ekran.isler import ADMIN
from tests.ekran.test_ilan_siparis import _tasmiyor, _ziyaretci


def _sql(q: str, args: tuple = ()) -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(q, args)


async def _mesaj(oda, metin: str, gecer: bool = True) -> None:
    await oda.get_by_label("Mesaj", exact=True).fill(metin)
    await oda.get_by_role("button", name="Gönder").click()
    if gecer:
        await expect(oda.locator(".rmsg.mine").last).to_contain_text(metin)
    else:
        await expect(oda.locator(".room-foot .err")).to_contain_text("Gönderilmedi")
        await oda.get_by_label("Mesaj", exact=True).fill("")


async def _teklif_ver(a, ctx, teklif, tutar: str, ad: str, no: str) -> None:
    """Ilk kez gelen kisi teklif verir: pencere, aydinlatma, numara dogrulama; yazdiklari durur."""
    await teklif.get_by_label("Teklifin (TL)").fill(tutar)
    await teklif.get_by_role("button", name=re.compile("teklif ver")).click()
    d = a.get_by_role("dialog").filter(has_text="teklif veriyorsun")
    await d.get_by_label("Adın soyadın").fill(ad)
    await d.get_by_label("Telefonun").fill("0" + no)
    await d.get_by_role("checkbox").check()
    await _tasmiyor(a)
    await d.get_by_role("button", name=re.compile("gönder")).click()
    await a.locator("#notice-go").click()
    await expect(a.get_by_label("Cep numaran")).to_be_visible()
    cerez = next(x["value"] for x in await ctx.cookies() if x["name"] == "n3_oturum")
    await a.get_by_role("dialog").last.get_by_role("button", name="Vazgeç").click()
    await isler.telefonu_dogrula(SimpleNamespace(api=SimpleNamespace(cookies={"n3_oturum": cerez})), "+90" + no)
    await d.get_by_role("button", name=re.compile("gönder")).click()


async def _acik_artirma(sayfa, kind: str | None = None) -> str:
    """Ozeti onaylanmis is; nesnesi sohbette sorulmus, basligi kisinin cumlesi degil."""
    kind = kind or next(x.key for x in actions.current().ordered() if actions.bid_spec(x.key))
    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    tur = next(t for t in catalog.current().types.values() if t.allows(kind))
    cons = {"type": tur.key, "matrix": {}, "facts": {}, "first_message": "Açık artırma yapmak istiyorum", "answers": [
        {"id": "a0", "label": "Satışa çıkaracağın şey", "value": "Antika saat", "shared": True, "type": "text"},
        {"id": "a1", "label": "Her artırımda en az ne kadar artsın?", "value": "100 TL", "shared": True, "type": "text"},
        {"id": actions.money_question(kind)["id"], "label": "Başlangıç fiyatı", "value": "10.000 TL", "raw": 10000, "shared": True, "type": "number"}],
        "place": {"city": "Samsun", "district": "Atakum", "by": "user"}}
    _sql("""UPDATE core.intents SET kind = %s, phase = 'pick_providers', state = 'awaiting_external', goal_summary = 'Açık artırma yapmak istiyorum',
                   constraints = (constraints - 'current_card_id') || %s::jsonb WHERE id = %s""", (kind, json.dumps(cons), iid))
    return iid


async def test_acik_artirma_bastan_sona(sayfa):
    p, iid = sayfa.page, await _acik_artirma(sayfa)
    await sayfa.open(f"/is/{iid}")
    kosul = p.locator(".bid-set")
    await expect(kosul.get_by_label(re.compile("Başlangıç fiyatı"))).to_have_value("10.000")
    await expect(kosul.get_by_label(re.compile("En az artış"))).to_have_value("100")
    await kosul.get_by_label("Süre").select_option(label="3 gün")
    await _tasmiyor(p)
    await sayfa.shot("artirma-yayin")
    kutu = p.locator(".card.group", has=kosul)
    await kutu.get_by_role("checkbox").check()
    await kutu.get_by_role("button", name=re.compile("[Yy]ayınla$")).click()
    await expect(p.locator(".bid").first).to_contain_text("Henüz teklif yok")
    await sayfa.shot("artirma-yayinda")
    with psycopg.connect(ADMIN) as c:
        lid = c.execute("SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]

    # Sahibi ilani herkes gibi gorur; yonetim dugmesi bellidir
    await sayfa.open(f"/is/{lid}")
    await expect(p.get_by_role("link", name="İlanını yönet")).to_be_visible()
    await expect(p.get_by_role("heading", level=1).filter(has_text=re.compile("[Aa]ntika saat"))).to_be_visible()
    await expect(p.locator("main").get_by_text("10.000 TL")).to_have_count(1)       # tutar bir kez yazar
    await sayfa.shot("artirma-sahibi")

    no = f"532{random.randrange(10**7):07d}"          # numara tek hesapta olabilir; her kosu kendi numarasini kullanir
    ctx, a = await _ziyaretci(sayfa)
    try:
        await a.goto(p.url)
        teklif = a.locator(".bid")
        await expect(teklif).to_contain_text("10.000 TL")
        await expect(teklif.locator(".bid-left")).to_contain_text(re.compile("gün|saat"))
        await _tasmiyor(a)
        await sayfa.shot("artirma-ziyaretci", a)
        await teklif.get_by_label("Teklifin (TL)").fill("9000")
        await teklif.get_by_role("button", name=re.compile("teklif ver")).click()
        await expect(teklif.locator(".say")).to_contain_text("En az 10.000")
        await teklif.get_by_label("Teklifin (TL)").fill("12500")
        await teklif.get_by_role("button", name=re.compile("teklif ver")).click()
        d = a.get_by_role("dialog").filter(has_text="teklif veriyorsun")
        await d.get_by_label("Adın soyadın").fill("Ayşe Yılmaz")
        await d.get_by_label("Telefonun").fill("0" + no)
        await d.get_by_role("checkbox").check()
        await _tasmiyor(a)
        await sayfa.shot("artirma-onay", a)
        await d.get_by_role("button", name=re.compile("gönder")).click()
        # Ilk kez gelen: once aydinlatma, sonra numara dogrulama istenir; yazdiklari durur
        await a.locator("#notice-go").click()
        await expect(a.get_by_label("Cep numaran")).to_be_visible()
        cerez = next(x["value"] for x in await ctx.cookies() if x["name"] == "n3_oturum")
        await a.get_by_role("dialog").last.get_by_role("button", name="Vazgeç").click()
        await isler.telefonu_dogrula(SimpleNamespace(api=SimpleNamespace(cookies={"n3_oturum": cerez})), "+90" + no)
        await d.get_by_role("button", name=re.compile("gönder")).click()
        await expect(teklif.locator(".bid-me")).to_contain_text("En yüksek teklif senin")
        await expect(teklif).to_contain_text("12.500 TL")
        await sayfa.shot("artirma-onde", a)

        _sql("UPDATE core.biddings SET ends_at = now() - interval '1 second' WHERE listing_id = %s", (lid,))
        await a.goto(a.url)
        await expect(a.locator(".bid")).to_contain_text("Kazandın")
        await sayfa.shot("artirma-kazandi", a)
        # Iki taraf sitede yazisir: numara hicbir yerde gorunmez, gun iki onayla belli olur, is konusmanin icinden biter (147)
        oda = a.locator(".room")
        await a.locator(".bid").get_by_role("button", name=re.compile("Mesaj yaz")).click()
        await _mesaj(oda, "Merhaba, saati ne zaman alabilirim?")
        await _mesaj(oda, f"0{no} numaramdan ara", gecer=False)
        await _tasmiyor(a)
        await sayfa.shot("konusma-kazanan", a)

        await sayfa.open(f"/is/{iid}")
        await expect(p.locator("#now")).to_contain_text("Ayşe Yılmaz")
        yaz = p.locator("#now").get_by_role("button", name=re.compile("Mesaj yaz"))
        await expect(yaz.locator(".room-badge")).to_have_text("1")
        await expect(p.locator("#now")).not_to_contain_text(no[-7:])
        await expect(p.locator("#now a[href^='tel:'], #now a[href*='wa.me']")).to_have_count(0)
        await _tasmiyor(p)
        await sayfa.shot("artirma-satici-kazanan")
        await yaz.click()
        kendi = p.locator(".room")
        await expect(kendi).to_contain_text("ne zaman alabilirim")
        await _mesaj(kendi, "Cumartesi uygun musun?")
        await kendi.get_by_role("button", name="Gün, yer ya da tutar öner").click()
        await kendi.get_by_label("Gün ve saat").fill((datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT10:00"))
        await kendi.get_by_label("Yer").fill("Atakum sahil, çay bahçesi")
        await _tasmiyor(p)
        await sayfa.shot("konusma-oneri-formu")
        await kendi.get_by_role("button", name="Öner", exact=True).click()
        await expect(kendi).to_contain_text("cevap bekliyor")
        await expect(oda.get_by_role("button", name="Kabul ediyorum")).to_be_visible(timeout=15_000)      # acik konusma kendiliginden yenilenir
        await _tasmiyor(a)
        await sayfa.shot("konusma-oneri", a)
        await oda.get_by_role("button", name="Kabul ediyorum").click()
        await expect(oda).to_contain_text("Gün belli")
        await expect(oda).to_contain_text("çay bahçesi")
        await sayfa.shot("konusma-gun-belli", a)
        # "Olmadi" (148): sebep secilir, otekine sorulur; "oyle degil" deyince is surer, anlasmazlikla kapatmak da elde olur
        await kendi.get_by_role("button", name="Olmadı", exact=True).click()
        await _tasmiyor(p)
        await kendi.get_by_role("button", name="Koşulda anlaşamadık").click()
        await sayfa.shot("olmadi-sebep")
        await kendi.get_by_role("button", name="Karşı tarafa sor").click()
        await expect(kendi).to_contain_text("cevap verecek")
        await expect(oda.get_by_role("button", name="Öyle değil")).to_be_visible(timeout=15_000)
        await _tasmiyor(a)
        await sayfa.shot("olmadi-soruldu", a)
        await oda.get_by_role("button", name="Öyle değil").click()
        await expect(oda.get_by_role("button", name="Anlaşmazlıkla kapat")).to_be_visible()
        await _tasmiyor(a)
        await sayfa.shot("olmadi-celisti", a)
        # Sikayet: gonderilince alindigi yazar, yazma kutusu geri gelir
        await oda.get_by_role("button", name="Şikâyet et").first.click()
        await oda.get_by_role("button", name="Diğer").click()
        await oda.locator(".rcard.form").get_by_role("button", name="Şikâyet et").click()
        await expect(oda).to_contain_text("Şikâyetin alındı")
        await expect(oda.get_by_label("Mesaj", exact=True)).to_be_visible()
        await oda.get_by_role("button", name=re.compile("^Onayla")).click()
        await expect(oda).to_contain_text("Onayını verdin")
        await a.get_by_role("dialog").get_by_role("button", name="Kapat").click()
        await expect(a.locator(".bid")).to_contain_text("onayını verdin")
        await p.get_by_role("dialog").get_by_role("button", name="Kapat").click()
        await expect(p.locator("#now .bid-win")).to_contain_text("çay bahçesi")
        await p.locator("#now").get_by_role("button", name=re.compile("^Onayla")).click()
        await expect(p.get_by_text("İş iki tarafın onayıyla kapandı").filter(visible=True).first).to_be_visible()
        await sayfa.shot("artirma-satildi")
        await a.goto(f"{a.url.split('/is/')[0]}/panelim")
        await expect(a.get_by_role("link", name=re.compile("ntika saat"))).to_be_visible()
    finally:
        await ctx.close()


async def test_yayindaki_eski_ilan_teklif_almaya_baslar(sayfa):
    """Teklif toplama yokken acilmis ilan: sahibi tek dugmeyle, yazdigi fiyat ve artisla baslatir; ilan adresi ayni kalir."""
    eski = next(k for k in actions.routes() if actions.is_listing(k) and not actions.bid_spec(k))
    p, iid = sayfa.page, await _acik_artirma(sayfa, eski)
    r = await sayfa.api.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    await sayfa.open(f"/is/{iid}")
    basla = p.get_by_role("button", name="Teklif almaya başla")
    await expect(p.locator(".bid-set").get_by_label(re.compile("Başlangıç fiyatı"))).to_have_value("10.000")
    await _tasmiyor(p)
    await sayfa.shot("eski-ilan")
    await basla.click()
    await expect(p.locator(".bid").first).to_contain_text("Henüz teklif yok")
    await expect(basla).to_have_count(0)
    await _tasmiyor(p)
    await sayfa.shot("eski-ilan-basladi")


async def test_ters_ihale_bastan_sona(sayfa):
    """Alan kisi tavan fiyatini yazar; veren dusurerek teklif verir; sure bitince en dusuk teklif isi alir (141)."""
    kind = next(x.key for x in actions.current().ordered() if (actions.bid_spec(x.key) or {}).get("best") == "low")
    p, iid = sayfa.page, await _acik_artirma(sayfa, kind)
    _sql("""UPDATE core.intents SET goal_summary = 'Ofis boyası', constraints = constraints || %s::jsonb WHERE id = %s""", (json.dumps({
        "first_message": "Ofisimi boyatmak için ters ihale açmak istiyorum", "matrix": {"object": "ofis boyası", "action": "yaptırmak"},
        "answers": [{"id": actions.money_question(kind)["id"], "label": "Tavan fiyat", "value": "20.000 TL", "raw": 20000, "shared": True, "type": "number"},
                    {"id": "alan", "label": "Kaç m²?", "value": "120 m²", "shared": True, "type": "text"}]}), iid))
    await sayfa.open(f"/is/{iid}")
    kosul = p.locator(".bid-set")
    await expect(kosul.get_by_label(re.compile("Tavan fiyat"))).to_have_value("20.000")
    await kosul.get_by_label(re.compile("En az düşüş")).fill("500")
    await _tasmiyor(p)
    await sayfa.shot("ihale-yayin")
    kutu = p.locator(".card.group", has=kosul)
    await kutu.get_by_role("checkbox").check()
    await kutu.get_by_role("button", name=re.compile("[Yy]ayınla$")).click()
    await expect(p.locator(".bid").first).to_contain_text("Tavan fiyat")
    with psycopg.connect(ADMIN) as c:
        lid = c.execute("SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]

    no = f"532{random.randrange(10**7):07d}"
    ctx, a = await _ziyaretci(sayfa)
    try:
        await a.goto(str(sayfa.api.base_url).rstrip("/") + f"/is/{lid}")
        teklif = a.locator(".bid")
        await expect(teklif).to_contain_text("En çok 20.000 TL")
        await expect(a.locator("#job")).not_to_contain_text("Satılık")
        await sayfa.shot("ihale-ziyaretci", a)
        await teklif.get_by_label("Teklifin (TL)").fill("25000")
        await teklif.get_by_role("button", name=re.compile("teklif ver")).click()
        await expect(teklif.locator(".say")).to_contain_text("En çok 20.000")
        await _teklif_ver(a, ctx, teklif, "15000", "Ayşe Yılmaz", no)
        await expect(teklif.locator(".bid-me")).to_contain_text("En düşük teklif senin")
        await sayfa.shot("ihale-onde", a)
        # Talep sahibi sitedeyken duyar: ana ekranda haber, iş listesinde ve iş ekranında tutar
        await sayfa.open("/")
        haber = p.locator(".hn-told")
        await expect(haber).to_contain_text("En düşük: 15.000 TL")
        await expect(p).to_have_title(re.compile(r"^\(1\)"))
        await _tasmiyor(p)
        await sayfa.shot("ihale-haber")
        await haber.get_by_role("button", name="Bak").click()
        await expect(p.locator("#jobbar")).to_contain_text("1 teklif · 15.000 TL")
        await expect(p.locator("#thread")).to_contain_text("Yeni teklif geldi: 15.000 TL")
        await expect(p.locator("#thread .lv-inline .msg.ai")).to_contain_text("En düşük: 15.000 TL")
        await sayfa.shot("ihale-is")
        await sayfa.open("/")
        await expect(p.locator("#home-say")).to_be_attached()
        await expect(haber).to_have_count(0)
        # Başkası geçince teklif veren ana ekranında görür (açık işi olmasa da)
        _sql("""INSERT INTO core.nodes (id, owner_id, kind, name) SELECT x, x, 'person', 'Öteki' FROM (SELECT uuidv7() AS x) t""")
        _sql("""INSERT INTO core.bids (listing_id, bidder_id, amount_try, contact, terms)
                SELECT %s, id, 14500, '{"name": "Öteki", "phone": "+905320000099"}', 'b1' FROM core.nodes WHERE name = 'Öteki' ORDER BY id DESC LIMIT 1""", (lid,))
        # Sahibi ilan sayfasında teklifleri tek tek açar; ad ve numara yazmaz
        await sayfa.open(f"/is/{lid}")
        teklifler = p.locator(".bid")
        await expect(teklifler.locator(".bid-list")).to_be_hidden()
        await teklifler.get_by_role("button", name=re.compile("2 teklif · 2 kişi")).click()
        satir = teklifler.locator(".bid-row")
        await expect(satir).to_have_count(2)
        await expect(satir.first).to_contain_text("14.500 TL")
        await expect(satir.first).to_contain_text("Tavan fiyattan 5.500 TL düşük")
        await expect(satir.nth(1)).to_contain_text("1. teklif veren · numarası doğrulanmış")
        await expect(teklifler).not_to_contain_text("Ayşe")
        await _tasmiyor(p)
        await sayfa.shot("ihale-teklifler")
        await teklifler.get_by_role("button", name=re.compile("Kapat")).click()
        await expect(satir.first).to_be_hidden()
        await teklifler.locator(".bid-v").click()                                       # tutara basınca da açılır
        await expect(satir.first).to_be_visible()
        await a.goto(str(sayfa.api.base_url).rstrip("/") + "/")
        await expect(a.locator(".hn-told")).to_contain_text("Teklifin geçildi: şu an 14.500 TL")
        await sayfa.shot("ihale-gecildi", a)
        await a.locator(".hn-told").get_by_role("button", name="Bak").click()
        await expect(a.locator(".bid")).to_contain_text("Teklifin geçildi")
        _sql("DELETE FROM core.bids WHERE listing_id = %s AND amount_try = 14500", (lid,))
        _sql("UPDATE core.biddings SET ends_at = now() - interval '1 second' WHERE listing_id = %s", (lid,))
        await a.goto(a.url)
        await expect(a.locator(".bid")).to_contain_text("İşi aldın")
        await a.get_by_role("button", name=re.compile("^Onayla")).click()
        await expect(a.locator(".bid")).to_contain_text("onayını verdin")
        await sayfa.open(f"/is/{iid}")
        await expect(p.locator("#now")).to_contain_text("Ters ihale bitti: Ayşe Yılmaz")
        await _tasmiyor(p)
        await sayfa.shot("ihale-kazanan")
        await p.get_by_role("button", name=re.compile("^Onayla")).click()
        await expect(p.get_by_text("İş iki tarafın onayıyla kapandı").filter(visible=True).first).to_be_visible()
    finally:
        await ctx.close()


async def test_teklif_ucreti_sart_ve_cevapsiz_kalma(sayfa):
    """Ucret teklif vermeden once gorunur ve bir kez alinir; kaybeden kazananin kisa adini ve sartini gorur; iki taraf "gorustuk" diyebilir (144)."""
    def fiyat(durum: str) -> None:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            for ad, kurus in (("bid_fee", 200), ("bid_deposit", 1000)):
                c.execute("""UPDATE core.nodes SET status = %s, attributes = attributes || jsonb_build_object('version', 1, 'rule',
                              jsonb_build_object('kind', 'fixed', 'amount_kurus', %s::int)) WHERE owner_id IS NULL AND kind = 'price' AND name = %s""", (durum, kurus, ad))

    lotlar: list = []

    def yukle(kurus: int) -> None:      # numarasini son dogrulayan kisiye kredi; gercek dogrulama misafirligi de bitirir
        with psycopg.connect(ADMIN, autocommit=True) as c:
            son = c.execute("SELECT owner_id FROM core.identities WHERE kind = 'phone' AND verified_at IS NOT NULL ORDER BY verified_at DESC LIMIT 1").fetchone()[0]
            c.execute("UPDATE core.nodes SET attributes = attributes - 'guest' WHERE id = %s", (son,))
            if kurus:
                c.execute("SET session_replication_role = replica")
                lotlar.append(c.execute("""INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, lot_expires_at)
                             SELECT x, %s, x, x, 'topup', %s, x, now() + interval '1 year' FROM (SELECT uuidv7() AS x) t RETURNING id""", (son, kurus)).fetchone()[0])
    kind = next(x.key for x in actions.current().ordered() if (actions.bid_spec(x.key) or {}).get("best") == "low")
    p, iid = sayfa.page, await _acik_artirma(sayfa, kind)
    _sql("""UPDATE core.intents SET goal_summary = 'Ofis boyası', constraints = constraints || %s::jsonb WHERE id = %s""", (json.dumps({
        "first_message": "Ofisimi boyatmak için ters ihale açmak istiyorum", "matrix": {"object": "ofis boyası", "action": "yaptırmak"},
        "answers": [{"id": actions.money_question(kind)["id"], "label": "Tavan fiyat", "value": "20.000 TL", "raw": 20000, "shared": True, "type": "number"}]}), iid))
    await sayfa.open(f"/is/{iid}")
    kutu = p.locator(".card.group", has=p.locator(".bid-set"))
    await kutu.get_by_role("checkbox").check()
    await kutu.get_by_role("button", name=re.compile("[Yy]ayınla$")).click()
    await expect(p.locator(".bid").first).to_contain_text("Tavan fiyat")
    with psycopg.connect(ADMIN) as c:
        lid = c.execute("SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
    # Sahibinin daha once cevap vermedigi bir ilani
    _sql("""INSERT INTO core.nodes (id, owner_id, kind, name, status) SELECT '00000000-0000-7000-8000-000000000144', owner_id, 'listing', 'Eski ilan', 'archived'
              FROM core.nodes WHERE id = %s ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id""", (lid,))
    _sql("""INSERT INTO core.biddings (listing_id, best, start_try, step_try, extend_min, steps, ends_at, status, silent)
            SELECT '00000000-0000-7000-8000-000000000144', best, start_try, step_try, extend_min, steps, now(), 'dropped', true FROM core.biddings WHERE listing_id = %s
            ON CONFLICT DO NOTHING""", (lid,))
    no = f"532{random.randrange(10**7):07d}"
    ctx, a = await _ziyaretci(sayfa)
    fiyat("active")
    try:
        # Ilan sahibi isterse depozito ayirir: once neyi kabul ettigi yazar
        await isler.telefonu_dogrula(sayfa, f"+90532{random.randrange(10**7):07d}")
        yukle(6000)
        await sayfa.open(f"/is/{lid}")
        await expect(p.locator(".bid-guard")).to_contain_text("kişi başı 10 TL")
        await p.get_by_role("button", name="Depozito ayır").click()
        onay = p.get_by_role("dialog").filter(has_text="Depozito ayırıyorsun")
        await expect(onay).to_contain_text("yanar")
        await _tasmiyor(p)
        await sayfa.shot("depozito-onay")
        await onay.get_by_role("button", name=re.compile("^10 kişi")).click()
        await expect(onay).to_contain_text("Önce kredi yükle")                      # kredisi 10 kisiye yetmez
        await onay.get_by_role("button", name=re.compile("^5 kişi")).click()
        await expect(onay).not_to_contain_text("Önce kredi yükle", use_inner_text=True)
        await onay.get_by_role("button", name=re.compile("Kabul ediyorum")).click()
        await expect(onay).to_have_count(0)
        await expect(p.locator(".bid-guard")).to_contain_text("kişi başına 10 TL yanar")
        await sayfa.shot("depozito-sahip")
        await a.goto(str(sayfa.api.base_url).rstrip("/") + f"/is/{lid}")
        teklif = a.locator(".bid")
        await expect(teklif).to_contain_text("1 ilanında kazanana yazmadı")
        await expect(teklif.locator(".bid-guard")).to_contain_text("Güvenceli ilan · 5 kişilik, 50 TL")
        await teklif.get_by_label("Teklifin (TL)").fill("15000")
        await teklif.get_by_role("button", name=re.compile("teklif ver")).click()
        d = a.get_by_role("dialog").filter(has_text="teklif veriyorsun")
        await d.get_by_label("Adın soyadın").fill("Ayşe Yılmaz")
        await d.get_by_label("Telefonun").fill("0" + no)
        await d.get_by_label("Şartın").fill("malzeme hariç, 5 günde biter")
        await d.get_by_role("checkbox").check()
        await d.get_by_role("button", name=re.compile("gönder")).click()
        await a.locator("#notice-go").click()
        await expect(a.get_by_label("Cep numaran")).to_be_visible()
        cerez = next(x["value"] for x in await ctx.cookies() if x["name"] == "n3_oturum")
        await a.get_by_role("dialog").last.get_by_role("button", name="Vazgeç").click()
        await isler.telefonu_dogrula(SimpleNamespace(api=SimpleNamespace(cookies={"n3_oturum": cerez})), "+90" + no)
        yukle(0)
        # Ucretli: kredisi yokken nereden yukleyecegi yazar
        await a.goto(a.url)
        await expect(teklif.locator(".bid-fee")).to_contain_text("2 TL")
        await _tasmiyor(a)
        await sayfa.shot("ucret-ilan", a)
        await teklif.get_by_label("Teklifin (TL)").fill("15000")
        await teklif.get_by_role("button", name=re.compile("teklif ver")).click()
        await d.get_by_label("Adın soyadın").fill("Ayşe Yılmaz")
        await d.get_by_label("Telefonun").fill("0" + no)
        await d.get_by_label("Şartın").fill("malzeme hariç, 5 günde biter")
        await d.get_by_role("checkbox").check()
        await expect(d.get_by_role("link", name="Kredi yükle")).to_be_visible()
        await _tasmiyor(a)
        await sayfa.shot("ucret-pencere", a)
        await d.get_by_role("button", name=re.compile("gönder")).click()
        await expect(d).to_contain_text("Kredin yetmiyor")
        yukle(1000)
        await d.get_by_role("button", name=re.compile("gönder")).click()
        await expect(teklif.locator(".bid-me")).to_contain_text("En düşük teklif senin")
        await teklif.get_by_role("button", name=re.compile("1 teklif")).click()
        await expect(teklif.locator(".bid-list")).to_contain_text("malzeme hariç")

        # Oteki daha dusuk verir ve kazanir: kaybeden kisa adini ve sartini gorur
        _sql("""INSERT INTO core.nodes (id, owner_id, kind, name) SELECT x, x, 'person', 'Kazanan144' FROM (SELECT uuidv7() AS x) t""")
        _sql("""INSERT INTO core.bids (listing_id, bidder_id, amount_try, contact, terms, note)
                SELECT %s, id, 14500, '{"name": "Mehmet Kaya", "phone": "+905320000098"}', 'b3', 'malzeme dahil, 3 günde biter'
                  FROM core.nodes WHERE name = 'Kazanan144' ORDER BY id DESC LIMIT 1""", (lid,))
        _sql("UPDATE core.biddings SET ends_at = now() - interval '1 second' WHERE listing_id = %s", (lid,))
        await a.goto(a.url)
        await expect(teklif.locator(".bid-me")).to_contain_text("Kazanan: Mehmet K.")
        await expect(teklif.locator(".bid-me")).to_contain_text("malzeme dahil, 3 günde biter")
        await expect(teklif).not_to_contain_text("Kaya")
        await _tasmiyor(a)
        await sayfa.shot("ucret-kaybeden", a)

        await sayfa.open(f"/is/{iid}")
        yaz = p.locator("#now").get_by_role("button", name=re.compile("Mesaj yaz"))
        await expect(p.locator(".bid-win")).to_contain_text("Yazmazsan iş kapanır")
        await expect(p.locator(".bid-win")).to_contain_text("malzeme dahil")
        await _tasmiyor(p)
        await sayfa.shot("ucret-sahip")
        await yaz.click()                                                            # ilk mesaj "gorustuk" yerine gecer (147)
        await _mesaj(p.locator(".room"), "Merhaba, ne zaman başlayabilirsiniz?")
        await p.get_by_role("dialog").get_by_role("button", name="Kapat").click()
        await expect(p.locator(".bid-win")).not_to_contain_text("Yazmazsan iş kapanır")
        with psycopg.connect(ADMIN) as c:
            assert c.execute("SELECT talked_at IS NOT NULL FROM core.biddings WHERE listing_id = %s", (lid,)).fetchone()[0]

        # Kazananla olmadi: siradakine sorulur, kabul edince is ona gecer (145)
        await p.get_by_role("button", name="Ben vazgeçtim", exact=True).click()      # once ne olacagini soyler (146)
        await expect(p.get_by_text("teklif aldıktan sonra vazgeçti").first).to_be_visible()
        await expect(p.get_by_role("button", name="Evet, işi kapat", exact=True)).to_be_visible()
        await _tasmiyor(p)
        await sayfa.shot("ben-vazgectim")
        birak = p.get_by_role("button", name=re.compile("^Cevap vermiyor"))
        await birak.click()
        await p.get_by_role("button", name="Evet, vazgeç", exact=True).click()
        sor = p.get_by_role("button", name=re.compile("^Sıradakine sor: 15.000 TL"))
        await expect(sor).to_be_visible()
        await expect(p.get_by_text("Sıradaki en iyi teklif 15.000 TL").first).to_be_attached()      # "teklifleri bekliyorum" yazmaz
        await expect(p.get_by_text("Teklifleri bekliyorum")).to_have_count(0)
        await sor.scroll_into_view_if_needed()
        await _tasmiyor(p)
        await sayfa.shot("siradaki-sahip")
        await sor.click()
        await expect(p.get_by_role("button", name="Sormayı bırak")).to_be_visible()
        await a.goto(a.url)
        await expect(teklif.locator(".bid-me")).to_contain_text("sıra sende")
        await _tasmiyor(a)
        await sayfa.shot("siradaki-teklif-veren", a)
        await teklif.get_by_role("button", name=re.compile("ile kabul ediyorum$")).click()
        await expect(teklif.locator(".bid-me")).to_contain_text("İşi aldın")
        await sayfa.open(f"/is/{iid}")
        await expect(p.locator("#now")).to_contain_text("Ayşe Yılmaz kazandı")
        await sayfa.shot("siradaki-kabul")
    finally:
        fiyat("proposed")
        with psycopg.connect(ADMIN, autocommit=True) as c:      # odemesiz yukleme defterde kalmasin: mutabakat denemeleri ayni veritabaninda
            c.execute("SET session_replication_role = replica")
            c.execute("DELETE FROM core.credit_ledger WHERE lot_id = ANY (%s)", (lotlar,))
        await ctx.close()
