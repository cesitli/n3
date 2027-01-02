"""Islem ucreti (149): ilan verirken ve teklif verirken onceden yazar; anlasan iki taraf ilk sozunden once payini ayirir, is bitince kesilir."""
import random
import re

import psycopg
from playwright.async_api import expect

from tests.ekran import isler
from tests.ekran.isler import ADMIN
from tests.ekran.test_acik_artirma import _acik_artirma, _mesaj, _sql, _teklif_ver
from tests.ekran.test_ilan_siparis import _tasmiyor, _ziyaretci


async def test_iki_taraf_payini_ayirir_is_bitince_kesilir(sayfa):
    lotlar: list = []

    def fiyat(durum: str) -> None:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            c.execute("""UPDATE core.nodes SET status = %s, attributes = attributes || '{"version": 1, "rule": {"kind": "percent", "bps": 100, "min_kurus": 1000, "max_kurus": 20000}}'
                          WHERE owner_id IS NULL AND kind = 'price' AND name = 'match_fee'""", (durum,))

    def yukle(kisi) -> None:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("UPDATE core.nodes SET attributes = attributes - 'guest' WHERE id = %s", (kisi,))
            c.execute("SET session_replication_role = replica")
            lotlar.append(c.execute("""INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, lot_expires_at)
                         SELECT x, %s, x, x, 'topup', 20000, x, now() + interval '1 year' FROM (SELECT uuidv7() AS x) t RETURNING id""", (kisi,)).fetchone()[0])

    p, iid = sayfa.page, await _acik_artirma(sayfa)
    ctx, a = await _ziyaretci(sayfa)
    fiyat("active")
    try:
        await sayfa.open(f"/is/{iid}")
        kutu = p.locator(".card.group", has=p.locator(".bid-set"))
        await expect(kutu).to_contain_text("iki taraftan eşit kesilir")
        await _tasmiyor(p)
        await sayfa.shot("islem-ucreti-yayin")
        await kutu.get_by_role("checkbox").check()
        await kutu.get_by_role("button", name=re.compile("[Yy]ayınla$")).click()
        await expect(p.locator(".bid").first).to_contain_text("Henüz teklif yok")
        with psycopg.connect(ADMIN) as c:
            lid, sahip = c.execute("SELECT constraints ->> 'listing_id', owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()
        await isler.telefonu_dogrula(sayfa, f"+90532{random.randrange(10**7):07d}")
        await a.goto(str(sayfa.api.base_url).rstrip("/") + f"/is/{lid}")
        teklif = a.locator(".bid")
        await _teklif_ver(a, ctx, teklif, "12500", "Ayşe Yılmaz", f"532{random.randrange(10**7):07d}")
        await expect(teklif.locator(".bid-me")).to_contain_text("En yüksek teklif senin")
        _sql("UPDATE core.biddings SET ends_at = now() - interval '1 second' WHERE listing_id = %s", (lid,))
        with psycopg.connect(ADMIN) as c:
            alan = c.execute("SELECT bidder_id FROM core.bids WHERE listing_id = %s", (lid,)).fetchone()[0]

        # Kazanan: kredisi yokken nereden yukleyecegi yazar, yazma kutusu kapalidir; ayirinca acilir
        await a.goto(a.url)
        await a.locator(".bid").get_by_role("button", name=re.compile("Mesaj yaz")).click()
        oda = a.locator(".room")
        await expect(oda).to_contain_text("İşlem ücreti 125 TL")
        await expect(oda.get_by_role("link", name="Kredi yükle")).to_be_visible()
        await expect(oda.get_by_label("Mesaj", exact=True)).to_be_hidden()
        await _tasmiyor(a)
        await sayfa.shot("islem-ucreti-yetmez", a)
        yukle(alan)
        yukle(sahip)
        await a.goto(a.url)
        await a.locator(".bid").get_by_role("button", name=re.compile("Mesaj yaz")).click()
        await expect(oda).to_contain_text("Karşı taraf da aynı tutarı ayırır")
        await sayfa.shot("islem-ucreti-ayir", a)
        await oda.get_by_role("button", name=re.compile("^125 TL ayır")).click()
        await _mesaj(oda, "Merhaba, saati ne zaman alabilirim?")
        await _tasmiyor(a)
        await sayfa.shot("islem-ucreti-ayrildi", a)

        await sayfa.open(f"/is/{iid}")
        await p.locator("#now").get_by_role("button", name=re.compile("Mesaj yaz")).click()
        kendi = p.locator(".room")
        await kendi.get_by_role("button", name=re.compile("^125 TL ayır")).click()
        await _mesaj(kendi, "Cumartesi uygun musun?")
        for o in (kendi, oda):
            await o.get_by_role("button", name=re.compile("^Onayla")).click()
        await expect(oda).to_contain_text("İşlem ücretin 125 TL kesildi")
        await _tasmiyor(a)
        await sayfa.shot("islem-ucreti-kesildi", a)
    finally:
        fiyat("proposed")
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET session_replication_role = replica")
            c.execute("DELETE FROM core.credit_ledger WHERE lot_id = ANY (%s)", (lotlar,))
        await ctx.close()
