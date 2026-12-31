"""Acik artirma bastan sona (140): satici kosullari yazip yayinlar, ziyaretci teklif verir, sure bitince kazanan belli olur ve
iki taraf onaylayinca is kapanir."""
import json
import random
import re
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
        await a.get_by_role("button", name=re.compile("^Onayla")).click()
        await expect(a.locator(".bid")).to_contain_text("onayını verdin")

        await sayfa.open(f"/is/{iid}")
        await expect(p.locator("#now")).to_contain_text("Ayşe Yılmaz")
        await expect(p.get_by_role("link", name="Ara", exact=True)).to_have_attribute("href", "tel:+90" + no)
        await _tasmiyor(p)
        await sayfa.shot("artirma-satici-kazanan")
        await p.get_by_role("button", name=re.compile("^Onayla")).click()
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
