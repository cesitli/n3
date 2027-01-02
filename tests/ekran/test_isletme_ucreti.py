"""Randevuda islem ucreti (150): isletme onaylarken tutari gorur, onaylarsa ayrilir; musterinin ekrani degismez."""
import re
from contextlib import contextmanager

import httpx
import psycopg
from playwright.async_api import expect

from tests.ekran.isler import ADMIN
from tests.ekran.test_ilan_siparis import _tasmiyor
from tests.ekran.test_takvim import SETUP, _kur, _saat
from tests.onayli import onayli
from tests.test_booking_tools_db import _body
from tests.test_flow_db import _guest


@contextmanager
def _ucret(sahip):
    """Kalem acik; yukle(): isletmeye 20 TL kredi."""
    lotlar: list = []

    def durum(d):
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            c.execute("""UPDATE core.nodes SET status = %s, attributes = attributes || '{"version": 1, "rule": {"kind": "fixed", "amount_kurus": 500}}'
                          WHERE owner_id IS NULL AND kind = 'price' AND name = 'job_fee'""", (d,))

    def yukle():
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET session_replication_role = replica")
            c.execute("UPDATE core.nodes SET attributes = attributes - 'guest' WHERE id = %s", (sahip,))
            c.execute("""INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) SELECT %s, 'phone', sha256(convert_to(%s::text, 'UTF8')), now()
                          WHERE NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = %s AND kind = 'phone')""", (sahip, str(sahip), sahip))
            lotlar.append(c.execute("""INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, lot_expires_at)
                         SELECT x, %s, x, x, 'topup', 2000, x, now() + interval '1 year' FROM (SELECT uuidv7() AS x) t RETURNING id""", (sahip,)).fetchone()[0])

    durum("active")
    try:
        yield yukle
    finally:
        durum("proposed")
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET session_replication_role = replica")
            c.execute("DELETE FROM core.credit_ledger WHERE lot_id = ANY (%s)", (lotlar,))


async def _iste(site, lid):
    async with httpx.AsyncClient(base_url=site) as m:
        await _guest(m)
        day, t = await _saat(m, lid)
        assert (await m.post(f"/v1/listings/{lid}/book", json=_body(day, t[2]))).status_code == 200


@onayli("isletme-ucreti")
async def test_isletme_onaylarken_tutari_gorur(sayfa, site):
    jid, lid = await _kur(sayfa, SETUP)
    with psycopg.connect(ADMIN) as c:
        sahip = c.execute("SELECT owner_id FROM core.nodes WHERE id = %s", (lid,)).fetchone()[0]
    with _ucret(sahip) as yukle:
        await _iste(site, lid)
        p = await sayfa.open(f"/is/{jid}")
        kutu = p.locator(".bk-req").first
        onayla = kutu.get_by_role("button", name="Onayla", exact=True)
        pencere = p.get_by_role("dialog", name=re.compile("İşlem ücreti"))

        await onayla.click()
        await expect(pencere).to_contain_text("Müşteri ödemez")
        await expect(pencere.get_by_role("link", name="Kredi yükle")).to_be_visible()
        await _tasmiyor(p)
        await sayfa.shot("isletme-ucreti-yetmez")
        await pencere.get_by_role("button", name="Vazgeç").click()
        await expect(onayla).to_be_enabled()                                  # vazgecince istek durur

        yukle()
        await onayla.click()
        await expect(pencere).to_contain_text("20 TL")
        await sayfa.shot("isletme-ucreti-onay")
        await pencere.get_by_role("button", name=re.compile("^5 TL ayır")).click()
        await expect(p.locator(".bk-req").first).to_contain_text("Onaylandı", ignore_case=True)
        await expect(pencere).to_be_hidden()
    durum = (await sayfa.api.get(f"/v1/jobs/{jid}/booking")).json()["requests"][0]["status"]
    assert durum == "confirmed"


async def test_kendiliginden_onay_izinsizse_sebebi_yazar(sayfa, site):
    jid, lid = await _kur(sayfa, {**SETUP, "auto": True})
    with _ucret(None):
        await _iste(site, lid)
        p = await sayfa.open(f"/is/{jid}")
        kutu = p.locator(".bk-req").first
        await expect(kutu).to_contain_text("Kendiliğinden onaylanmadı")
        await kutu.evaluate("e => e.scrollIntoView({block: 'center'})")
        await sayfa.shot("isletme-ucreti-izin-yok")
        await expect(kutu.get_by_role("link", name=re.compile("Sormadan alınabilecekler"))).to_be_visible()
        await _tasmiyor(p)
