"""Cumleyle arama ekranda (Sozlesmeler 1.10). Tur ve islem sozlukten secilir."""
import re

import psycopg
import pytest
from playwright.async_api import expect

from tests.ekran import isler
from tests.onayli import onayli


@pytest.fixture
def temiz():
    yield
    with psycopg.connect(isler.ADMIN, autocommit=True) as c:
        c.execute("DELETE FROM core.nodes WHERE kind = 'listing' AND attributes ->> 'topic' = ANY(%s)", ([x.ad.lower() for x in isler.aranabilir()],))


SOZ = "Zerdalik"     # yalniz bu dosyanin kayitlarinda gecer


async def _kur(e):
    """Uyan iki kayit, tutari asan bir kayit; sahibi baska biri. Donus: aranan ve adlari ucuzdan pahaliya."""
    x = isler.aranabilir()[0]
    r = await e.api.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    assert r.status_code == 200, r.text
    await isler.yayindakiler(e.api, [x.kayit(x.secenek[0], 480_000, f" {SOZ} A"), x.kayit(x.secenek[0], 410_000, f" {SOZ} B"), x.kayit(x.secenek[0], 560_000, f" {SOZ} C")])
    e.api.cookies.clear()
    return x


async def _sigar(p):
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"), "Sayfa yana tasiyor"


@onayli("ana-arama")
async def test_ilk_ziyaretci_cumleyle_arar(sayfa, temiz):
    """Metni okumadan yazan kisi: okuyunca aramasi suruyor; en uygun kayit ekranda, is acilmiyor."""
    x = await _kur(sayfa)
    p = await sayfa.open("/")
    await p.locator(".modal, dialog, [role=dialog]").get_by_role("button", name="Şimdi değil").click()
    await p.fill("#ask-input", x.cumle(500_000, SOZ))
    await p.click("#ask-go")
    await p.check("#notice-ok")
    await p.click("#notice-go")
    uyan = p.locator(".fd-list:not(.near) .fd-item")
    await expect(uyan).to_have_count(2)
    await expect(uyan.first).to_contain_text("410.000")
    await expect(uyan.first).to_be_in_viewport()
    await expect(p.locator(".fd-list.near .fd-item")).to_have_count(1)
    await expect(p.locator(".fd-list.near .fd-why")).to_be_visible()
    await expect(p.locator(".flow-box")).to_have_count(0)
    await _sigar(p)


@onayli("ana-arama-daralt")
async def test_olcut_cikar_daralt_incele_ise_cevir(sayfa, temiz):
    x = await _kur(sayfa)
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", x.cumle(500_000, SOZ))
    await p.click("#ask-go")
    uyan = p.locator(".fd-list:not(.near) .fd-item")
    await expect(uyan).to_have_count(2)
    # olcut cikar: tutar siniri kalkinca ucu de uyar
    await p.locator("button.fd-chip", has_text=re.compile(r"500\.000")).click()
    await expect(uyan).to_have_count(3)
    # kisa ek ekrandaki listeyi degistirir; ikinci liste birikmez
    await p.fill("#ask-input", "450 bine kadar")
    await p.click("#ask-go")
    await expect(uyan).to_have_count(1)
    await expect(p.locator(".fd")).to_have_count(1)
    # kayda dokununca inceleme penceresi; kapaninca liste yerinde
    await uyan.first.click()
    pencere = p.locator(".rv-box")
    await expect(pencere.locator(".rv-view")).to_contain_text("410.000")
    await expect(pencere.get_by_role("link", name="Sayfasını aç")).to_have_attribute("href", re.compile(r"^/is/[0-9a-f-]{36}$"))
    await _sigar(p)
    await p.keyboard.press("Escape")
    await expect(pencere).to_have_count(0)
    # is yalniz kisi isteyince baslar
    await expect(p.locator(".flow-box")).to_have_count(0)
    await p.get_by_role("button", name=re.compile("iş başlat")).click()
    await expect(p.locator(".flow-box")).to_be_visible()


@onayli("ana-arama-resim")
async def test_resimli_kayit_listede_buyuk_resmiyle(sayfa, temiz):
    from tests.ekran.test_ilan import RESIM

    await sayfa.guest()
    x = await isler.yayin_adimi(sayfa, urun=True)
    r = await sayfa.api.post(f"/v1/jobs/{x['id']}/photos", content=RESIM[0]["buffer"], headers={"content-type": "image/jpeg"})
    assert r.status_code == 200, r.text
    lid = await isler.yayinla(sayfa, x["id"])
    sayfa.api.cookies.clear()
    ara = await _kur(sayfa)
    with psycopg.connect(isler.ADMIN, autocommit=True) as c:      # ayni resim aranan kayitlara
        c.execute("""UPDATE core.nodes SET attributes = attributes || jsonb_build_object('photos',
                       (SELECT attributes -> 'photos' FROM core.nodes WHERE id = %s)) WHERE kind = 'listing' AND name LIKE %s""", (lid, f"%{SOZ}%"))
    await sayfa.guest()
    p = await sayfa.open("/")
    await p.fill("#ask-input", ara.cumle(500_000, SOZ))
    await p.click("#ask-go")
    satir = p.locator(".fd-item").first
    await expect(satir.locator("img")).to_be_visible()
    k = await satir.locator("img").bounding_box()
    assert k["width"] >= 80 and k["height"] >= 80
    assert await satir.locator("img").evaluate("(i) => i.decode().then(() => i.naturalWidth > 0)")
    await expect(satir.locator(".fd-price")).to_be_visible()
    await _sigar(p)
