"""Adimli is: ihtiyac yazilir, sistem adimlari cikarir ve kendi payini kendiliginden yapar, kisi kendi adimini isaretler, sonunda karsilandi mi diye sorulur."""
import re

from playwright.async_api import expect

from tests.ekran import isler
from tests.onayli import onayli


async def _sigar(p):
    assert await p.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"), "Sayfa yana tasiyor"


async def _ac(sayfa):
    await sayfa.guest()
    r = (await sayfa.api.post("/v1/chat", json={"message": "Babam emekli oldu, evde çok sıkılıyor"})).json()
    p = await sayfa.open("/is/" + r["intent_id"])
    return r["intent_id"], p, p.locator(".stepc")


@onayli("adimli-is")
async def test_adimlar_kendiliginden_baslar_ve_ihtiyac_sorulur(sayfa):
    iid, p, kart = await _ac(sayfa)
    adim = kart.locator(".st")
    await expect(adim.nth(0)).to_have_class(re.compile("done"))          # sistemin payi: dugmeye basmadan yazildi
    await expect(adim.nth(0).locator(".st-out")).to_contain_text("Bahçe")
    await expect(adim.nth(0).get_by_role("button", name="Kopyala")).to_be_visible()
    await expect(adim.nth(2).get_by_role("button")).to_have_count(0)      # sirasi gelmeyen adimin dugmesi yok
    await _sigar(p)
    await sayfa.shot("adimlar")
    await adim.nth(1).get_by_role("button", name="Yaptım").click()
    await expect(adim.nth(1)).to_have_class(re.compile("done"))
    await adim.nth(2).get_by_role("button", name="Kendim hallettim").click()
    await expect(kart.get_by_text("İhtiyacın karşılandı mı?")).to_be_visible()
    await sayfa.shot("bitti")
    await kart.get_by_role("button", name=re.compile("^Evet")).click()
    await expect(p.locator(".donecard")).to_be_visible()
    await expect(p.locator("#add-form")).to_be_hidden()


async def test_sohbetten_adim_eklenir_ve_eksik_yazilir(sayfa):
    iid, p, kart = await _ac(sayfa)
    await expect(kart.locator(".st")).to_have_count(3)
    await expect(kart.locator(".st").first).to_have_class(re.compile("done"))
    await p.fill("#add-input", "Bir de yürüyüş grubu ekle")
    await p.press("#add-input", "Enter")
    await expect(kart.locator(".st")).to_have_count(4)
    await expect(p.locator("#thread .msg.ai").last).to_contain_text("yeniledim")
    await kart.locator(".st").nth(1).get_by_role("button", name="Yapamadım").click()
    await expect(kart.locator(".st.no")).to_have_count(1)
    await _sigar(p)


async def test_usta_yalniz_bir_adimdir(sayfa):
    iid, p, kart = await _ac(sayfa)
    await kart.locator(".st").nth(1).get_by_role("button", name="Yaptım").click()
    await kart.locator(".st").nth(2).locator(".btn.primary").click()
    await expect(p.locator(".flow-box")).to_be_visible()                 # o adimin isi pencerede acilir, bu is durur
    p = await sayfa.open("/is/" + iid)
    await expect(p.locator(".stepc").get_by_role("button", name=re.compile("^İşi aç"))).to_be_visible()


async def _yaz(p, soz):
    await p.fill("#add-input", soz)
    await p.press("#add-input", "Enter")


async def test_iptal_yazinca_is_kapanir(sayfa):
    iid, p, kart = await _ac(sayfa)
    await expect(kart.locator(".st").first).to_have_class(re.compile("done"))
    await _yaz(p, "İptal")                                                 # ilerlemesi var: once sorulur
    await expect(p.locator("#thread").get_by_role("button", name="İşi kapat")).to_be_in_viewport(ratio=1)
    await p.wait_for_timeout(600)                                          # yerlesen kart soruyu asagi itmesin
    await expect(p.locator("#thread").get_by_role("button", name="İşi kapat")).to_be_in_viewport(ratio=1)
    await _sigar(p)
    await sayfa.shot("iptal")
    await _yaz(p, "Kapat")
    await expect(p.locator("#home-say")).to_contain_text("kapattım")
    assert (await sayfa.api.get(f"/v1/jobs/{iid}")).json()["closed"]


async def test_pencerede_iptal_pencereyi_de_kapatir(sayfa):
    iid, _, _ = await _ac(sayfa)
    p = await sayfa.open(f"/?islem={iid}")
    ic = p.frame_locator(".flow-box iframe")
    await expect(ic.locator(".stepc .st").first).to_have_class(re.compile("done"))
    for soz in ("İptal", "Kapat"):
        await ic.locator("#add-input").fill(soz)
        await ic.locator("#add-input").press("Enter")
        if soz == "İptal":
            await expect(ic.locator("#thread").get_by_role("button", name="İşi kapat")).to_be_in_viewport(ratio=1)
            await sayfa.shot("pencere-iptal")
    await expect(p.locator(".flow-box")).to_have_count(0)
    await expect(p.locator("#home")).to_contain_text("kapattım")
    await expect(p.locator("#home-sugg")).to_be_hidden()                   # kapanan isin onerisi ana ekranda kalmaz
    await p.wait_for_timeout(500)
    await expect(p.locator("#home-sugg")).to_be_hidden()
    await sayfa.shot("kapandi")


@onayli("adimli-sayfa")
async def test_is_donusunce_adi_degisir_ve_sayfa_adimdan_acilir(sayfa):
    iid, p, kart = await _ac(sayfa)
    await expect(kart.locator(".st").first).to_have_class(re.compile("done"))
    await _yaz(p, "Emekli değil, veteriner kliniği")
    ac = kart.get_by_role("button", name="Sayfanı hazırla")
    await expect(ac).to_be_visible()
    await expect(p.locator("#jobbar")).to_contain_text("Veteriner kliniği")
    await _sigar(p)
    await sayfa.shot("donustu")
    await ac.click()
    await expect(p.locator(".flow-box")).to_be_visible()                 # kurulum formu ustte acilir, adimlar altta durur
    await sayfa.shot("sayfa-formu")


async def test_ana_ekranda_ihtiyac_cumleleri(sayfa):
    """Ana ekran tur ve islemden once ihtiyaci sorar; cumle kutuya yazilir, kisi gonderince adimli is baslar."""
    await sayfa.guest()
    p = await sayfa.open("/")
    kart = p.locator("#needs .need")
    await expect(kart.first).to_be_visible()
    once = await kart.all_inner_texts()
    await _sigar(p)
    await sayfa.shot("ihtiyac")
    await p.get_by_role("button", name="Başka örnekler").click()
    assert await kart.all_inner_texts() != once
    soz = await kart.first.inner_text()
    await kart.first.click()
    await expect(p.locator("#ask-input")).to_have_value(soz)
    await expect(p.locator("#eq")).to_be_visible()                       # denklem yerinde durur


@onayli("iptal-kapatir")
async def test_sayfa_kurarken_iptal_isi_ve_pencereyi_kapatir(sayfa):
    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/chat", json={"message": "Kuaför sayfası açmak istiyorum"})).json()["intent_id"]
    p = await sayfa.open(f"/?islem={iid}")
    ic = p.frame_locator(".flow-box iframe")
    await expect(ic.locator("form.card").first).to_be_visible()
    await ic.locator("#add-input").fill("İptal")
    await ic.locator("#add-input").press("Enter")
    await expect(p.locator(".flow-box")).to_have_count(0)
    await expect(p.locator("#home")).to_contain_text("kapattım")
    assert (await sayfa.api.get(f"/v1/jobs/{iid}")).json()["closed"]
    await sayfa.shot("kapandi")


@onayli("kapat-pencere")
async def test_yayindaki_iste_kapat_pencereyi_kapatir(sayfa):
    from tests.test_booking_db import SETUP

    await sayfa.guest()
    iid = (await sayfa.api.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await sayfa.api.post(f"/v1/jobs/{iid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    p = await sayfa.open(f"/?islem={iid}")
    ic = p.frame_locator(".flow-box iframe")
    await ic.locator("#add-input").fill("Kapat")
    await ic.locator("#add-input").press("Enter")
    await expect(p.locator(".flow-box")).to_have_count(0)
    await expect(p.locator("#home")).to_contain_text("yayında kalıyor")
    await _sigar(p)
    await sayfa.shot("pencere")
    p = await sayfa.open("/is/" + iid)                                     # tam sayfada ana ekrana donulur
    await _yaz(p, "Kapat")
    await expect(p.locator("#home-say")).to_contain_text("yayında kalıyor")
    assert not (await sayfa.api.get(f"/v1/jobs/{iid}")).json().get("closed")


@onayli("son-pencere")
async def test_son_pencereyi_ac_kapatilan_pencereyi_acar(sayfa):
    await sayfa.guest()
    yeni = lambda soz: sayfa.api.post("/v1/chat", json={"message": soz})  # noqa: E731
    ilk, _ = (await yeni("Evimi boyatmak istiyorum")).json()["intent_id"], await yeni("Bisikletimi satmak istiyorum")
    p = await sayfa.open(f"/?islem={ilk}")
    kutu, ic = p.locator(".flow-box"), p.frame_locator(".flow-box iframe")
    await expect(ic.locator("#add-input")).to_be_visible()
    await kutu.get_by_role("button", name="Pencereyi kapat").click()
    await expect(kutu).to_have_count(0)
    await p.fill("#ask-input", "Son pencereyi aç")
    await p.press("#ask-input", "Enter")
    await expect(kutu.locator(".flow-t")).to_contain_text("boyatmak")
    await expect(p.locator("#home-say")).to_contain_text("penceresini açıyorum")
    await sayfa.shot("acildi")


@onayli("kayit-sohbet")
async def test_kaydin_sayfasinda_da_sohbet_var(sayfa, site):
    """Ilan sayfasi: yazma kutusu elde, sayfa basindan acilir; yazilan ayni sayfada cevaplanir. Ilk kez gelen metni gorup cumlesiyle surer."""
    from tests.ekran.test_ilan_siparis import _tasmiyor, _ziyaretci

    await sayfa.guest()
    x = await isler.yayin_adimi(sayfa, urun=True)
    lid = await isler.yayinla(sayfa, x["id"])
    p = await sayfa.open(f"/is/{lid}")                       # sahibi
    await expect(p.locator("#ask-input")).to_be_in_viewport(ratio=1)
    assert await p.evaluate("scrollY") == 0
    await _tasmiyor(p)
    await sayfa.shot("sahibi")
    ctx, a = await _ziyaretci(sayfa)
    sahip, sayfa.page = sayfa.page, a
    await a.goto(f"{site}/is/{lid}", wait_until="networkidle")
    kutu = a.locator("#ask-input")
    await expect(kutu).to_be_in_viewport(ratio=1)
    assert await a.evaluate("scrollY") == 0
    fiyat = a.locator("#jobcard button.primary:visible")
    k, f = await kutu.bounding_box(), await fiyat.bounding_box()
    assert k["y"] + k["height"] <= f["y"] or f["y"] + f["height"] <= k["y"], "yazma kutusu dugmeyi ortuyor"
    await sayfa.shot("ziyaretci")
    await kutu.fill("Merhaba")
    await kutu.press("Enter")
    await a.get_by_role("dialog").get_by_role("button", name="Devam et").click()
    await expect(a.locator("#home-say .bubble.me")).to_have_text("Merhaba")
    await expect(kutu).to_have_value("")                                      # cevap geldi
    await expect(a.locator("#home-say .bubble").nth(1)).to_be_in_viewport()
    await expect(a.locator("#jobcard h1")).to_be_attached()                  # ayni sayfadayiz
    await _tasmiyor(a)
    await sayfa.shot("cevap")
    # vekil sayfanin bolumunu acar
    async def bolum(route):
        r = await route.fetch()
        await route.fulfill(response=r, json={**await r.json(), "to": "message", "reply": "Sahibine sorabilirsin."})
    await a.route("**/v1/chat", bolum)
    await kutu.fill("Sahibine sorayım")
    await kutu.press("Enter")
    await expect(a.locator("[data-block=message]").get_by_label("Not", exact=True)).to_be_in_viewport(ratio=1)
    await sayfa.shot("bolum")
    await a.unroute("**/v1/chat")
    await kutu.fill("Kapat")
    await kutu.press("Enter")
    await a.wait_for_url(re.compile(r"/$"))
    await expect(a.locator("#home #ask-input")).to_be_visible()              # kutu ana ekrana doner
    sayfa.page = sahip
    await ctx.close()


async def test_pencerede_acilan_kayitta_sohbet_ve_kapat(sayfa):
    """Kayit acilir pencerede: kutu orada da var, "Kapat" yalniz pencereyi kapatir."""
    await sayfa.guest()
    x = await isler.yayin_adimi(sayfa, urun=True)
    lid = await isler.yayinla(sayfa, x["id"])
    p = await sayfa.open("/")
    await p.evaluate("(l) => localStorage.setItem('n3_son', JSON.stringify([l]))", lid)
    await p.fill("#ask-input", "Son pencereyi aç")
    await p.press("#ask-input", "Enter")
    ic = p.frame_locator(".flow-box iframe").locator("#ask-input")
    await expect(ic).to_be_visible()
    await ic.fill("Kapat")
    await ic.press("Enter")
    await expect(p.locator(".flow-box")).to_have_count(0)
