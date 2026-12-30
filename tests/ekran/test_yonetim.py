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
