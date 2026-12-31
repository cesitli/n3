"""Yonetim: kurulmamis adim ve celisen sonuc yoneticiye gorunur, karar ekranda verilir (docs/Onayli-Ekranlar.md)."""
import re

from playwright.async_api import expect

from tests.ekran.test_araclar import uye_yap
from tests.onayli import onayli
from tests.test_attribution_db import _book, _make_due, _page
from tests.test_booking_db import _as, _new_guest


@onayli("yonetim-celiski")
async def test_yonetici_celisen_sonuca_karar_verir(sayfa):
    cl = sayfa.api
    isletme, jid, lid = await _page(cl)
    musteri = await _new_guest(cl)
    bid = await _book(cl, lid, "0532 111 22 33" if sayfa.size == "telefon" else "0532 111 22 44")
    await _as(cl, isletme)
    assert (await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})).status_code == 200
    _make_due(bid)
    kayit = next(b for b in (await cl.get(f"/v1/jobs/{jid}/booking")).json()["requests"] if b["id"] == bid)["result"]["result_id"]
    assert (await cl.post(f"/v1/results/{kayit}/attest", json={"answer": "not_done"})).status_code == 200
    await _as(cl, musteri)
    assert (await cl.post(f"/v1/results/{kayit}/attest", json={"answer": "done"})).json()["state"] == "disputed"

    await _new_guest(cl)
    is_ = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, is_, "trust", "owner")
    await sayfa.guest()
    p = await sayfa.open("/yonetim")
    await expect(p.get_by_role("heading", name=re.compile("^Kurulum"))).to_be_visible()
    kart = p.locator(".card", has=p.get_by_text("Müşteri: Gittim, hizmet aldım")).first
    await expect(kart).to_contain_text("İşletme: Gelmedi")
    await kart.scroll_into_view_if_needed()
    await sayfa.shot("celiski")
    await expect(kart).to_contain_text("Randevu")
    n = await p.locator(".card", has=p.get_by_text("Müşteri: Gittim, hizmet aldım")).count()
    await kart.get_by_label("Gerekçe").fill("İki taraf arandı, randevu yapılmamış")
    await kart.get_by_role("button", name="Gerçekleşmedi").click()
    await expect(p.locator(".card", has=p.get_by_text("Müşteri: Gittim, hizmet aldım"))).to_have_count(n - 1)


@onayli("yonetim-kurulum")
async def test_eksik_adim_adiyla_ve_komutuyla_yazar(sayfa):
    await sayfa.guest()
    is_ = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, is_, "owner")

    async def eksik(route):
        d = await (await route.fetch()).json()
        d["setup"]["missing"] = [{"file": "131_health_open.sql", "title": "Sağlıkta genel alanlar",
                                  "command": "sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/131_health_open.sql"}]
        await route.fulfill(json=d)
    await sayfa.page.route("**/v1/admin", eksik)
    p = await sayfa.open("/yonetim")
    await expect(p.locator(".cmds")).to_contain_text("131_health_open.sql")
    await expect(p.locator(".cmds")).to_contain_text("systemctl restart")
    await expect(p.get_by_text("Sağlıkta genel alanlar")).to_be_visible()
    await expect(p.get_by_role("button", name="Komutları kopyala")).to_be_visible()
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    await sayfa.shot("kurulum")


def _fatura(sahip, ok: bool) -> str:
    """Baskasinin karti ile odenmis kredi: fatura kesilemedi (vergi dairesi hatali) ya da kesildi."""
    import json
    import secrets

    import psycopg

    from tests.test_flow_db import ADMIN
    oid = "N3E" + secrets.token_hex(10).upper()
    bill = {"kind": "company", "name": "Örnek Boya Ltd. Şti.", "email": "muhasebe@ornek.com", "tax_id": "1234567890",
            "tax_office": "Çankya", "address": "Deneme Sk. No 1", "city": "Samsun"}
    pol = "FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default'"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        # Yukleme kapaliysa yalniz bu islemin icinde acilir ve islem bitmeden eski haline doner: paralel ekranlar gormez
        with c.transaction():
            st, at = c.execute(f"SELECT status, attributes {pol}").fetchone()
            c.execute("SET LOCAL ROLE n3_admin")
            c.execute(f"""UPDATE core.nodes SET status = 'active', attributes = attributes || '{{"version": 1}}'
                           WHERE id = (SELECT id {pol})""")
            c.execute("RESET ROLE")
            c.execute("SELECT set_config('app.owner_id', %s, true)", (str(sahip),))
            c.execute("SELECT core.payment_start('paytr', %s, 10000, %s::jsonb, NULL)", (oid, json.dumps(bill, ensure_ascii=False)))
            c.execute("SELECT core.payment_settle(%s, true, 10000, 'ref')", (oid,))
            c.execute("SET LOCAL ROLE n3_admin")
            c.execute(f"UPDATE core.nodes SET status = %s, attributes = %s::jsonb WHERE id = (SELECT id {pol})", (st, json.dumps(at)))
            c.execute("RESET ROLE")
        pid = c.execute("UPDATE core.payments SET invoice_uuid = gen_random_uuid() WHERE merchant_oid = %s RETURNING id", (oid,)).fetchone()[0]
        c.execute("""UPDATE core.jobs SET status = %s, last_error = %s WHERE job_type = 'invoice_issue' AND payload ->> 'payment_id' = %s""",
                  ("done" if ok else "failed", None if ok else "vergi dairesi bulunamadi", str(pid)))
        c.execute("SELECT core.payment_invoice_record(%s, %s, %s, %s)", (pid, ok, "DNM2026000000077" if ok else None, "EFATURA" if ok else None))
    return oid


async def test_finans_kesilemeyen_faturayi_duzeltip_yeniden_keser(sayfa):
    import psycopg

    from tests.test_flow_db import ADMIN
    cl = sayfa.api
    await _new_guest(cl)
    alan = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, alan)                       # kredi yalniz dogrulanmis hesaba
    with psycopg.connect(ADMIN, autocommit=True) as c:
        sahip = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (alan,)).fetchone()[0]
        if not c.execute("SELECT to_regprocedure('core.admin_invoices()')").fetchone()[0]:
            import pytest
            pytest.skip("133_admin_invoices.sql yuklu degil")
    hatali, kesilen = _fatura(sahip, False), _fatura(sahip, True)
    cl.cookies.clear()                               # yonetici: ayri bir misafir
    await sayfa.guest()
    is_ = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, is_, "finance")
    p = await sayfa.open("/yonetim/ayarlar")
    await expect(p.get_by_role("heading", name="Faturalar")).to_be_visible()
    await p.get_by_role("button", name="Adresleri aç").click()
    await expect(p.locator("section, .card", has=p.get_by_role("heading", name="Hediye gönderebileceğin müşteriler")).first).to_contain_text("henüz yok")
    kart = p.locator(".card", has=p.get_by_text(hatali)).first
    await expect(kart).to_contain_text("Kesilemedi")
    await expect(kart).to_contain_text("vergi dairesi")
    await kart.get_by_role("button", name="Fatura bilgisini düzelt").click()
    daire = kart.get_by_label("Vergi dairesi")
    await expect(daire).to_have_value("Çankya")
    await daire.fill("Çankaya")
    await kart.get_by_label("Gerekçe").fill("Vergi dairesi yanlış yazılmış")
    await kart.scroll_into_view_if_needed()
    await sayfa.shot("fatura-duzelt")
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    await kart.get_by_role("button", name="Yeniden kes").click()
    await expect(p.get_by_text("sıraya alındı")).to_be_visible()
    await expect(p.locator(".card", has=p.get_by_text(hatali)).first).to_contain_text("Sırada")
    with psycopg.connect(ADMIN, autocommit=True) as c:
        assert c.execute("SELECT billing ->> 'tax_office', invoice_status FROM core.payments WHERE merchant_oid = %s",
                         (hatali,)).fetchone() == ("Çankaya", "pending")

    kart = p.locator(".card", has=p.get_by_text(kesilen)).first
    await expect(kart.get_by_role("link", name="PDF'i aç")).to_be_visible()
    await kart.get_by_role("button", name="Panelde iptal ettim").click()
    await kart.get_by_label("Gerekçe").fill("Unvan hatalı, panelde iptal edildi")
    await kart.get_by_role("button", name="İptal edildi olarak işaretle").click()
    await kart.get_by_role("button", name="Eminim, işaretle").click()
    await expect(p.get_by_text("iptal edildi olarak işaretlendi")).to_be_visible()
    await expect(p.locator(".card", has=p.get_by_text(kesilen)).first).to_contain_text("Panelde iptal edildi")


async def test_finans_musteriye_odeme_istegi_gonderir_musteri_kredimden_oder(sayfa):
    """Yonetici numara, tutar ve aciklama yazar; baglanti ve WhatsApp mesaji hazir gelir. Numaranin sahibi baglantiyi
    acinca istek Kredim'de acik gelir, fatura bilgisiyle odeme adimina gecer (deneme kurulusu). Misafire giris sorulur."""
    import hashlib
    import hmac
    import json

    import psycopg
    import pytest

    from tests.test_flow_db import ADMIN
    cl = sayfa.api
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.admin_pay_requests()')").fetchone()[0]:
            pytest.skip("134_payment_requests.sql yuklu degil")
    await _new_guest(cl)
    alan = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, alan)
    numara = "05" + str(int.from_bytes(__import__("os").urandom(4), "big") % 10**9).zfill(9)
    ozet = hmac.new(b"t" * 64, ("+90" + numara[1:]).encode(), hashlib.sha256).digest()      # sunucunun N3_HMAC_KEY'i
    pol = "FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default'"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        sahip = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (alan,)).fetchone()[0]
        c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', %s, now())", (sahip, ozet))
        st, at = c.execute(f"SELECT status, attributes {pol}").fetchone()
        c.execute("SET ROLE n3_admin")
        c.execute(f"""UPDATE core.nodes SET status = 'active', attributes = attributes || '{{"version": 1}}' WHERE id = (SELECT id {pol})""")
        c.execute("RESET ROLE")
    musteri_cerez = cl.cookies.get("n3_oturum")
    try:
        cl.cookies.clear()                                   # yonetici: ayri bir misafir
        await sayfa.guest()
        is_ = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
        await uye_yap(sayfa, is_, "finance")
        p = await sayfa.open("/yonetim/ayarlar")
        await expect(p.get_by_role("heading", name="Müşteri ödemeleri")).to_be_visible()
        await p.get_by_role("button", name="Elle ödeme kaydı").click()
        await expect(p.get_by_role("button", name="Onaya gönder")).to_be_visible()
        await p.get_by_role("button", name="Ödeme isteği oluştur").click()
        await expect(p.get_by_role("button", name="Onaya gönder")).to_be_hidden()
        await p.get_by_label("Müşterinin cep numarası").fill(numara)
        await p.get_by_label("Tutar").fill("1.250")
        await p.get_by_label("Ne için").fill("Yıllık sponsorlu yer")
        await p.get_by_role("button", name="İsteği oluştur").click()
        await expect(p.get_by_text("İstek oluşturuldu")).to_be_visible()
        await expect(p.get_by_text("Bu numarayla bir hesap var")).to_be_visible()
        await expect(p.get_by_role("button", name="Bağlantıyı kopyala").first).to_be_visible()
        wa = await p.get_by_role("link", name="WhatsApp'tan gönder").first.get_attribute("href")
        assert wa.startswith("https://wa.me/90" + numara[1:]) and "kredim%3Fistek%3D" in wa
        assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        await sayfa.shot("odeme-istegi")
        with psycopg.connect(ADMIN, autocommit=True) as c:
            rid = str(c.execute("SELECT id FROM core.payment_requests WHERE phone_hmac = %s", (ozet,)).fetchone()[0])
        await p.get_by_role("button", name="Tamam").click()
        kart = p.locator(".card", has=p.get_by_text("Yıllık sponsorlu yer · 1.250 TL")).first
        await expect(kart).to_contain_text("Bekliyor")

        # Baska bir misafir baglantiyi acarsa giris sorulur
        cl.cookies.clear()
        await sayfa.page.context.clear_cookies()
        await sayfa.guest()
        p = await sayfa.open(f"/kredim?istek={rid}")
        await expect(p.get_by_role("button", name="Numaramla giriş yap")).to_be_visible()

        # Numaranin sahibi: istek acik, odeme adimi
        cl.cookies.clear()
        cl.cookies.set("n3_oturum", musteri_cerez)
        await sayfa.page.context.clear_cookies()
        await sayfa.guest()
        p = await sayfa.open(f"/kredim?istek={rid}")
        await expect(p.get_by_role("heading", name="Ödeme isteklerin")).to_be_visible()
        adim = p.locator(".pay-step").first
        await expect(adim).to_contain_text("Yıllık sponsorlu yer: 1.250 TL")
        await adim.get_by_label("Fatura adı").fill("Deneme Kişi")
        await adim.get_by_label("E-posta").fill("deneme@ornek.com")
        await adim.get_by_label("Fatura adresi").fill("Deneme Sk. No 1")
        await adim.get_by_label("İlçe").fill("İlkadım")
        await adim.get_by_label("İl", exact=True).fill("Samsun")
        await adim.get_by_label("Cep telefonu").fill(numara)
        hediye = adim.get_by_label("bana hediye gönderebilirsiniz")
        await expect(hediye).not_to_be_checked()                       # istege bagli: bos gelir
        await adim.get_by_label("okudum, onaylıyorum").check()
        await adim.get_by_role("button", name="Ödeme adımına geç").click()
        odeme = p.locator(".pay-step", has=p.get_by_text("Ne için")).first
        await expect(odeme).to_contain_text("Yıllık sponsorlu yer")
        await expect(odeme).to_contain_text("1.250 TL")
        await expect(odeme.locator("iframe.pay-frame")).to_be_visible()
        assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        await sayfa.shot("odeme-istegi-musteri")
        # Hediye izni ayrica verilir, Kredim'den geri alinir
        p = await sayfa.open(f"/kredim?istek={rid}")
        adim = p.locator(".pay-step").first
        await expect(adim.get_by_label("İlçe")).to_have_value("İlkadım")
        await adim.get_by_label("bana hediye gönderebilirsiniz").check()
        await adim.get_by_label("okudum, onaylıyorum").check()
        await sayfa.shot("odeme-hediye-izni")
        await adim.get_by_role("button", name="Ödeme adımına geç").click()
        await expect(p.locator(".pay-step iframe.pay-frame")).to_be_visible()
        p = await sayfa.open("/kredim")
        await expect(p.get_by_role("heading", name="Hediye gönderimi")).to_be_visible()
        await sayfa.shot("hediye-izni-kayitli")
        await p.get_by_role("button", name="İznimi geri al").click()
        await expect(p.get_by_role("heading", name="Hediye gönderimi")).to_have_count(0)
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            c.execute(f"UPDATE core.nodes SET status = %s, attributes = %s::jsonb WHERE id = (SELECT id {pol})", (st, json.dumps(at)))


async def test_yapilamayan_isler_gorunur_ve_karar_verilir(sayfa):
    from tests.test_gaps_db import _q

    _q("DELETE FROM core.gaps")
    _q("DELETE FROM core.gap_fixes")
    await sayfa.guest()
    is_ = (await sayfa.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    await uye_yap(sayfa, is_, "catalog", "owner")
    _q("DELETE FROM core.gaps")
    _q("INSERT INTO core.gaps (signal, key, label) VALUES ('cannot', 'ucak bileti almak', 'Uçak bileti almak'), ('wrong', 'bahceye ne yapilir', 'Bahçeye ne yapılır')")
    _q("INSERT INTO core.gap_hits (gap_id, owner_id) SELECT g.id, i.owner_id FROM core.gaps g, core.intents i WHERE g.signal = 'cannot' AND i.id = %s", is_)
    p = await sayfa.open("/yonetim")
    await p.get_by_role("button", name="Şimdi incele").click()                  # gece kendiliginden de yapilir
    kart = p.locator(".gapfix", has=p.locator("b", has_text="Uçak bileti almak"))
    await expect(kart).to_contain_text("1 kişi")
    for yazi in ("Neden:", "Çözüm önerim:"):
        await expect(kart).to_contain_text(yazi)
    await kart.scroll_into_view_if_needed()
    await sayfa.shot("eksikler")
    assert await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    await kart.get_by_role("button", name="Yapılsın").click()
    await expect(kart).to_contain_text("Yapılacak")
    await kart.get_by_role("button", name="Artık yapılıyor").click()
    await expect(kart).to_have_count(0)
