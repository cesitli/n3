"""Haberler (app/news.py): randevu iki tarafa da ana ekranda soylenir, "Bak" anlattigi yeri acar, gorulen bir daha cikmaz."""
import re

import httpx
import psycopg
from playwright.async_api import expect

from tests.ekran.conftest import NOTICE
from tests.ekran.test_ilan_siparis import _tasmiyor, _ziyaretci
from tests.ekran.test_takvim import SETUP, _kur, _saat
from tests.test_flow_db import ADMIN


def _sql(q: str, args: tuple = ()) -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(q, args)


async def test_randevu_haberi_iki_tarafa(sayfa, site):
    _, lid = await _kur(sayfa, SETUP)
    gun, saat = await _saat(sayfa.api, lid)
    ctx, a = await _ziyaretci(sayfa)
    async with httpx.AsyncClient(base_url=site, headers={"origin": site}) as musteri:
        try:
            await musteri.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": NOTICE})
            await ctx.add_cookies([{"name": "n3_oturum", "value": musteri.cookies["n3_oturum"], "url": site}])
            await ctx.add_init_script(f"try {{ localStorage.setItem('n3_notice', '{NOTICE}') }} catch (_) {{}}")
            ids = []
            for t in saat[:2]:
                r = await musteri.post(f"/v1/listings/{lid}/book", json={"services": ["Saç kesimi"], "day": gun, "time": t, "name": "Ayşe Yılmaz", "phone": "0532 111 22 33", "consent": True})
                assert r.status_code == 200, r.text
                ids.append(r.json()["booking_id"])

            p = await sayfa.open("/")
            haber = p.locator(".hn-told")
            await expect(haber).to_have_count(2)
            await expect(haber.first).to_contain_text(re.compile("Ayşe Yılmaz randevu istiyor.*Onayını bekliyor"))
            await expect(p).to_have_title(re.compile(r"^\(2\)"))
            await _tasmiyor(p)
            await sayfa.shot("isletme")
            await haber.first.get_by_role("button", name="Tamam").click()
            await expect(haber).to_have_count(1)
            await haber.get_by_role("button", name="Bak").click()                 # takvim o gunu acar
            await expect(p.locator(".cal-ev").filter(has_text="Ayşe").first).to_be_visible()
            await sayfa.open("/")
            await expect(p.locator("#home-say")).to_be_attached()
            await expect(haber).to_have_count(0)

            await a.goto(site + "/", wait_until="networkidle")
            await expect(a.locator(".hn-told")).to_have_count(0)                 # kendi istegi haber degildir
            for i, ok in ((ids[0], True), (ids[1], False)):
                assert (await sayfa.api.post(f"/v1/bookings/{i}/decide", json={"accept": ok})).status_code == 200
            await a.goto(site + "/", wait_until="networkidle")
            await expect(a.locator(".hn-told").filter(has_text="onayladı")).to_contain_text(saat[0])
            await expect(a.locator(".hn-told").filter(has_text="kabul etmedi")).to_contain_text(saat[1])
            await _tasmiyor(a)
            await sayfa.shot("musteri", a)
            await a.locator(".hn-told").filter(has_text="onayladı").get_by_role("button", name="Bak").click()
            await expect(a.get_by_role("heading", name="Randevularım")).to_be_in_viewport()      # dogru sekme ve bolum
            await sayfa.shot("musteri-bak", a)

            _sql("UPDATE core.bookings SET starts_at = now() + interval '20 hours', ends_at = now() + interval '20 hours 30 minutes' WHERE id = %s", (ids[0],))
            await a.goto(site + "/", wait_until="networkidle")
            await expect(a.locator(".hn-told").filter(has_text="randevun var")).to_have_count(1)
            await sayfa.shot("hatirlatma", a)
        finally:
            await ctx.close()


async def test_cok_haber_ekrani_kaplamaz(sayfa):
    """Ilk ucu acik durur, gerisi tek dugmeyle gelir."""
    _, lid = await _kur(sayfa, SETUP)
    for _ in range(5):
        _sql("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
                SELECT owner_id, 'system', 'app', 'internal', 'place_claim_rejected', jsonb_build_object('place_id', uuidv7(), 'reason', 'Numara eşleşmedi') FROM core.nodes WHERE id = %s""", (lid,))
    p = await sayfa.open("/")
    await expect(p.locator(".card.hn-told")).to_have_count(3)
    await _tasmiyor(p)
    await p.get_by_role("button", name="2 haber daha").click()
    await expect(p.locator(".card.hn-told")).to_have_count(5)
