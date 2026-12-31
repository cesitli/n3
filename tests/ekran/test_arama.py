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
    await p.mouse.click(5, 5)      # aydinlatma penceresinin disina dokunmak kapatir
    await p.fill("#ask-input", x.cumle(500_000, SOZ))
    await p.click("#ask-go")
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
    await expect(pencere.get_by_role("link", name="Tam sayfa")).to_have_attribute("href", re.compile(r"^/is/[0-9a-f-]{36}$"))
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


@onayli("arama-muadil")
async def test_aranan_yoksa_muadili_ve_hizmeti_ayri_baslikta(sayfa, temiz):
    """Sunucunun bulduğu muadiller "bu" diye değil, muadil başlığında ve nedeniyle; hizmete dokununca o istek başlar."""
    x = await _kur(sayfa)
    await sayfa.guest()
    p = await sayfa.open("/")
    r = await sayfa.api.post("/v1/chat", json={"message": x.cumle(500_000, SOZ)})
    d = r.json()
    blok = next(b for b in d["screen"]["blocks"] if b["type"] == "results")
    kayit = blok["items"][0]
    blok |= {"items": [], "near": [], "total": 0, "alts": [{**kayit, "why": ["ışığı keser, camı aynı biçimde örter"]}],
             "services": [{"label": "Halı yıkama", "say": "Halı yıkama için teklif almak istiyorum"}]}
    d["reply"] = "Aradığın ürün şu an satışta yok."
    gelen = []

    async def cevap(route):
        gelen.append(route.request.post_data_json["message"])
        await route.fulfill(json=d)
    await p.route("**/v1/chat", cevap)
    await p.fill("#ask-input", "tül perde arıyorum")
    await p.click("#ask-go")
    liste = p.locator(".fd")
    await expect(liste.get_by_text(re.compile("^Muadil ürünler"))).to_be_visible()
    await expect(liste.locator(".fd-list.alts .fd-why")).to_contain_text("ışığı keser")
    await expect(liste.locator(".fd-list:not(.near) .fd-item")).to_have_count(0)
    await expect(liste.get_by_role("button", name="Bu aramayla iş başlat")).to_be_visible()
    await _sigar(p)
    await sayfa.shot("muadil")
    await liste.get_by_role("button", name=re.compile("^Halı yıkama")).click()
    await expect(p.locator(".bubble.me").last).to_contain_text("Halı yıkama için teklif")
    assert gelen[-1].startswith("Halı yıkama")


async def test_almak_secilince_urunler_sorunun_ustunde_durur(sayfa, temiz):
    """Adini yazip kartta "Almak" diyen kisi: satistaki urunler gorunur, is ve siradaki sorusu yerinde kalir."""
    x = await _kur(sayfa)
    await sayfa.guest()
    blok = next(b for b in (await sayfa.api.post("/v1/chat", json={"message": x.cumle(500_000, SOZ)})).json()["screen"]["blocks"] if b["type"] == "results")
    r = (await sayfa.api.post("/v1/chat", json={"message": "Casio saat"})).json()
    p = await sayfa.open("/is/" + r["intent_id"])

    async def cevap(route):      # deneme modeli raf secmez: sunucunun gercek yanitina urun listesi eklenir (tests/test_shelf_db.py)
        d = await (g := await route.fetch()).json()
        d |= {"reply": "Satışta buna uyan 2 ürün var.", "screen": {"schema_version": "1", "screen": "chat.assistant", "place": "chat", "head": [], "blocks": [{**blok, "start": ""}]}}
        await route.fulfill(response=g, json=d)
    await p.route("**/v1/cards/answer", cevap)
    kart = p.locator("form.card").first
    await kart.get_by_text("Almak", exact=True).click()
    if await (devam := kart.get_by_role("button", name="Devam")).is_visible():
        await devam.click()
    liste = p.locator(".fd")
    await expect(liste.locator(".fd-list:not(.near) .fd-item")).to_have_count(2)
    await expect(p.get_by_text("Satışta buna uyan 2 ürün var.").first).to_be_visible()
    await expect(liste.get_by_role("button", name="Bu aramayla iş başlat")).to_have_count(0)      # is zaten acik
    await expect(p.locator("form.card")).to_have_count(1)
    assert (await liste.bounding_box())["y"] < (await p.locator("form.card").bounding_box())["y"]
    await p.wait_for_timeout(600)                                    # sayfa yerlesti: sona kaymamis olmali
    await expect(liste.locator(".fd-item").first).to_be_in_viewport()
    await _sigar(p)
    await sayfa.shot("almak")
    await liste.locator(".fd-item").first.click()
    await expect(p.locator(".rv-wrap")).to_be_visible()
