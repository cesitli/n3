"""Kurumsal ve yasal sayfalar (veritabani gerekmez): fiyatlar, iletisim, mesafeli satis, on bilgilendirme,
teslimat/iade/iptal, gizlilik ve KVKK. Odeme kuruluslarinin incelemesi bunlari oturum acmadan gorur."""
import re

import httpx
import pytest

from app import legal
from app.main import app

ACTIVE = {"topup_open": True, "packages_kurus": [10000, 25000], "max_topup_kurus": 500000,
          "max_balance_kurus": 2500000, "refund_window_days": 14, "refunds_per_month": 3, "lot_valid_days": None,
          "vat_rate": 0.2, "payment_ttl_minutes": 30, "terms_version": "deneme-067"}
PRICES = [{"key": "sponsored_slot_day", "label": "Sponsorlu yer (gün)", "description": "Arama ve listelerde.",
           "version": 1, "mandate": False, "rule": {"kind": "fixed", "amount_kurus": 5000}, "rule_text": "50 TL"}]


def _stub(monkeypatch, pol, prices, psp_on=True):
    async def load():
        if isinstance(pol, Exception):
            raise pol
        return pol, prices, psp_on
    monkeypatch.setattr(legal, "_load_offer", load)
    legal._CACHE.update(at=0.0, val=None)


@pytest.fixture
async def cl():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
        yield c
    legal._CACHE.update(at=0.0, val=None)


@pytest.mark.parametrize("slug", list(legal.PAGES))
async def test_pages_open_without_session(cl, monkeypatch, slug):
    _stub(monkeypatch, ACTIVE, PRICES)
    r = await cl.get(f"/{slug}")
    assert r.status_code == 200
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert '<meta name="robots" content="index, follow">' in r.text
    assert f'data-page="{slug}"' in r.text
    assert 'class="site-foot"' in r.text and "{{" not in r.text
    # Metin sunucuda kurulur; tek betik "Geri bildirim" bağlantısının ekran görüntüsüdür
    assert r.text.count("<script src") == 1 and 'src="/static/bildir.js' in r.text


def test_texts_have_only_known_fields():
    o = {"policy_open": False, "open": False, "packages": [], "terms": legal.seed_policy(), "prices": []}
    for slug in legal.PAGES:
        legal.render(slug, o)                     # bilinmeyen {{alan}} KeyError verir


async def test_prices_page_buyable(cl, monkeypatch):
    _stub(monkeypatch, ACTIVE, PRICES)
    r = await cl.get("/fiyatlar")
    t = r.text
    assert 'href="/kredim?paket=10000"' in t and 'href="/kredim?paket=25000"' in t
    assert "100 kredi" in t and "100 TL" in t and "KDV dahil" in t and "onay sürecinde" not in t
    assert "83,33 TL + KDV 16,67 TL" in t         # 100 TL = 83,33 + 16,67 (%20)
    assert "Sponsorlu yer (gün)" in t and "50 TL" in t
    assert "anında" in t and "Fiziksel ürün ya da kargo yoktur" in t
    assert 'application/ld+json' in t and '"priceCurrency": "TRY"' in t


async def test_prices_page_packages_from_admin(cl, monkeypatch):
    """075: sira ve maddeler yoneticiden (kacislanmis), iade ve gecerlilik politikadan."""
    packs = [{"amount_kurus": 50000, "notes": ["Ekipler <b>için</b>"]}, {"amount_kurus": 10000, "notes": []}]
    _stub(monkeypatch, {**ACTIVE, "packages_kurus": [50000, 10000], "packages": packs}, PRICES)
    t = (await cl.get("/fiyatlar")).text
    assert t.index('data-kurus="50000"') < t.index('data-kurus="10000"')
    assert "<li>Ekipler &lt;b&gt;için&lt;/b&gt;</li>" in t and "e-Arşiv / e-Fatura e-postanıza" not in t
    assert t.count("14 gün içinde iade") == 2 and t.count("<li>Kredi süresiz geçerli</li>") == 2


async def test_prices_page_bonus_credit(cl, monkeypatch):
    """077: hediye ayri yazilir; fiyat ve KDV yalniz odenen tutardan."""
    packs = [{"amount_kurus": 50000, "bonus_kurus": 5000, "notes": []}, {"amount_kurus": 10000, "notes": []}]
    _stub(monkeypatch, {**ACTIVE, "packages_kurus": [50000, 10000], "packages": packs}, PRICES)
    t = (await cl.get("/fiyatlar")).text
    assert "<h2>550 kredi</h2>" in t and "500 + 50 hediye" in t and "416,67 TL + KDV 83,33 TL" in t
    assert t.count("Hediye kredi paraya çevrilmez") == 1 and '"550 hizmet kredisi"' in t and '"500.00"' in t
    t = (await cl.get("/mesafeli-satis-sozlesmesi")).text
    assert "500 kredi + 50 hediye kredi" in t and "kalan hediye kredisi iptal olur" in t


async def test_prices_page_package_contents(cl, monkeypatch):
    """091: ad, etiket, haklar ve satis kosullari gorunur (kacislanmis); baglantiyla satilan paket listelenmez, biten paket alinamaz."""
    packs = [{"amount_kurus": 50000, "notes": [], "name": "Usta & Esnaf", "intro": "Ekipler için", "badge": "Kampanya", "highlight": True,
              "until": "2026-12-31", "for": ["org"], "limit": 2, "rights": [{"price_key": "listing_fee", "count": 5}], "rights_days": 90},
             {"amount_kurus": 10000, "notes": [], "stock": 3, "left": 0}, {"amount_kurus": 20000, "notes": [], "name": "Sana özel", "hidden": True}]
    _stub(monkeypatch, {**ACTIVE, "packages_kurus": [50000, 10000, 20000], "packages": packs, "right_units": {"listing_fee": "ilan yayını"}}, PRICES)
    t = (await cl.get("/fiyatlar")).text
    for x in ('class="pack pack-star"', "<h2>Usta &amp; Esnaf</h2>", "Kampanya", "Ekipler için", "<li>5 ilan yayını</li>", "Son gün 31.12.2026",
              "Yalnız işletme ve kurum hesapları için", "Hesap başına en çok 2 kez", "Haklar 90 gün geçerli", "Tükendi", "schema.org/SoldOut"):
        assert x in t, x
    assert "Sana özel" not in t and 'href="/kredim?paket=10000"' not in t
    t = (await cl.get("/mesafeli-satis-sozlesmesi")).text
    assert "500 kredi, 5 ilan yayını (haklar 90 gün geçerli)" in t and "Sana özel" not in t


async def test_prices_page_policy_closed_shows_no_price(cl, monkeypatch):
    # Onaylanmamis fiyat yayimlanmaz (Anayasa 7.9)
    _stub(monkeypatch, {**ACTIVE, "topup_open": False, "packages_kurus": []}, [])
    t = (await cl.get("/fiyatlar")).text
    assert "/kredim?paket=" not in t and "ld+json" not in t
    assert "kısa süre içinde burada yayımlanacak" in t


async def test_prices_page_psp_off_steps_open_no_sale(cl, monkeypatch):
    _stub(monkeypatch, ACTIVE, PRICES, psp_on=False)
    t = (await cl.get("/fiyatlar")).text
    # odeme kurulusu incelemede: adimlar yurunur, odeme alinmadigi acikca yazar; arama motoruna "satista" denmez
    assert "100 TL" in t and 'href="/kredim?paket=10000"' in t
    assert "onay sürecinde" in t and "ödeme alınmaz" in t and "ld+json" not in t


async def test_pages_survive_database_error(cl, monkeypatch):
    _stub(monkeypatch, RuntimeError("veritabani yok"), [])
    r = await cl.get("/teslimat-iade-ve-iptal")
    assert r.status_code == 200
    assert f"<b>{legal.seed_policy()['refund_window_days']} gün</b>" in r.text   # kosullar tohumdan
    assert (await cl.get("/fiyatlar")).status_code == 200


async def test_terms_follow_active_policy(cl, monkeypatch):
    _stub(monkeypatch, {**ACTIVE, "refund_window_days": 7, "lot_valid_days": 365}, [])
    t = (await cl.get("/mesafeli-satis-sozlesmesi")).text
    assert "sonraki 7 gün içinde" in t and "yüklemeden itibaren 365 gündür" in t
    assert "deneme-067" in t
    assert "100 kredi" in t                       # paket tablosu


async def test_placeholders_marked_and_escaped(cl, monkeypatch):
    # Doldurulmamis deger isaretli, dis deger kacisli gorunur; bos istege bagli alan (KEP) satiri hic gorunmez
    c = {**legal.company(), "unvan": "[ŞİRKET UNVANI]", "adres": "A <b>& B", "kep": ""}
    monkeypatch.setattr(legal, "company", lambda: c)
    _stub(monkeypatch, ACTIVE, [])
    t = (await cl.get("/iletisim")).text
    assert '<mark class="ph">[ŞİRKET UNVANI]</mark>' in t
    assert "A &lt;b&gt;&amp; B" in t
    assert "KEP adresi" not in t
    assert legal.missing() == ["unvan"]


@pytest.mark.parametrize("slug", list(legal.PAGES))
async def test_company_file_is_filled(cl, monkeypatch, slug):
    """Depodaki sirket.json tam: hicbir sayfada yer tutucu kalmaz."""
    _stub(monkeypatch, ACTIVE, [])
    assert legal.missing() == []
    t = (await cl.get(f"/{slug}")).text
    assert 'class="ph"' not in t and (legal.PAGES[slug].get("info") or legal.company()["yururluk"] in t)


async def test_footer_on_home_and_links_resolve(cl, monkeypatch):
    _stub(monkeypatch, ACTIVE, [])
    r = await cl.get("/")
    assert 'class="site-foot"' in r.text and 'href="/fiyatlar"' in r.text
    assert 'href="/gizlilik-ve-kvkk"' in r.text
    for href in set(re.findall(r'href="(/[a-z-]+)"', r.text.split('class="site-foot"', 1)[1])):
        assert (await cl.get(href)).status_code == 200, href


def test_vat_split():
    assert legal.vat_split(10000, 0.2) == (8333, 1667)
    assert sum(legal.vat_split(25000, 0.2)) == 25000


async def test_retention_periods_match_settings(cl, monkeypatch):
    """Gizlilik metni ve ayar ayni sureyi soyler; uyenin is kaydi kendiliginden silinmez (089). Baslangictaki kisa ozet
    veri sorumlusunu, onaysiz bilgi gitmedigini ve anonim kopyayi yazar, gerisi (kapatma dahil) bu sayfadadir."""
    from app.config import Settings
    from app.web import STATIC_DIR

    _stub(monkeypatch, ACTIVE, PRICES)
    assert Settings.model_fields["closed_job_retention_days"].default == 3 * 365
    page = " ".join((await cl.get("/gizlilik-ve-kvkk")).text.split())
    notice = " ".join((STATIC_DIR / "index.html").read_text(encoding="utf-8").split())
    assert "kapanmış işin sohbeti 36 ay" in page and "Üyelerin iş kayıtları" in page
    assert "Misafir oturumu 30 gün" in page and "7 gün sonra silinir" in page and "konumu yalnız il" in page
    ozet = notice[notice.index('id="notice-text"'):notice.index("</section>", notice.index('id="notice-text"'))]
    assert 'href="/gizlilik-ve-kvkk"' in ozet and "onayladığın" in ozet and "anonim" in ozet and "Panelim" in page
    home = (await cl.get("/")).text
    assert "Veri sorumlusu: " in home and "<!--veri-sorumlusu-->" not in home


INFO = [k for k, p in legal.PAGES.items() if p.get("info")]


@pytest.mark.parametrize("slug", INFO)
async def test_info_pages_describe_the_assistant(cl, monkeypatch, slug):
    """Tanitim sayfasi: Google'da kesilmez, yasal tarih tasimaz, sayfalar birbirine ve ana ekrana baglanir."""
    from app import seo
    _stub(monkeypatch, ACTIVE, PRICES)
    t = (await cl.get(f"/{slug}")).text
    p = legal.PAGES[slug]
    assert len(p["title"]) <= seo.TITLE_MAX and len(p["description"]) <= seo.DESC_MAX
    body = t.split('<article id="legal"')[1].split("</article>")[0]
    assert "Son güncelleme" not in body and 'href="/"' in body and any(f'href="/{o}"' in body for o in INFO if o != slug)
    assert f'href="/{slug}"' in legal.footer_html()


async def test_info_lists_come_from_the_dictionaries(cl, monkeypatch):
    """Asistanin cumleleri modullerden, vekilin isleri vekil sozlugunden: yeni eklenen kendiliginden gorunur."""
    import json

    from app import modules
    _stub(monkeypatch, ACTIVE, PRICES)
    t = (await cl.get("/isletme-asistani")).text
    assert all(a.say in t for m in modules.REGISTRY.values() for a in m.actions if a.say)
    skills = json.loads((legal.SEED.parent / "agent_skills.json").read_text(encoding="utf-8"))["skills"]
    t = (await cl.get("/ajan")).text
    assert all(x["label"] in t for x in skills.values())


def test_payment_provider_is_named_in_footer(monkeypatch):
    """Uye isyeri sozlesmesi: acik olan odeme kurulusunun cumlesi ve baglantisi her sayfanin altinda yazar."""
    from app import legal

    s = legal.get_settings()
    monkeypatch.setattr(s, "psp", "paytr")
    f = legal.footer_html()
    assert "PAYTR Ödeme ve Elektronik Para Kuruluşu A.Ş. tarafından sağlanmaktadır." in f and 'href="https://www.paytr.com"' in f
    monkeypatch.setattr(s, "psp", "off")
    assert "PAYTR" not in legal.footer_html()


async def test_pages_name_only_configured_payment_providers(cl, monkeypatch):
    """Yalniz anahtari girilmis kurulusun adi yazilir: basvurusu suren ya da kapanan kurulus fiyat, alt bilgi ve on
    bilgilendirme metninde gecmez."""
    from app.config import get_settings
    for k in ("N3_IYZICO_API_KEY", "N3_IYZICO_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("N3_PAYTR_MERCHANT_ID", "123456")
    monkeypatch.setenv("N3_PAYTR_MERCHANT_KEY", "AbCdEfGhIjKlMnOp")
    monkeypatch.setenv("N3_PAYTR_MERCHANT_SALT", "QrStUvWxYz012345")
    get_settings.cache_clear()
    try:
        _stub(monkeypatch, ACTIVE, PRICES)
        for slug in ("fiyatlar", "on-bilgilendirme-formu"):
            t = (await cl.get(f"/{slug}")).text
            assert "PayTR" in t and "iyzico" not in t, slug
        monkeypatch.setenv("N3_PSP_SHOWN", "iyzico")          # basvuru incelemesi suresince ad yazilir
        get_settings.cache_clear()
        legal._CACHE.update(at=0.0, val=None)
        t = (await cl.get("/fiyatlar")).text
        assert "PayTR ve iyzico" in t and "/static/iyzico-logo-band.png" in t      # iyzico logo bandi alt bilgide
        assert (await cl.get("/static/iyzico-logo-band.png")).status_code == 200
        monkeypatch.delenv("N3_PSP_SHOWN")
        get_settings.cache_clear()
        assert "iyzico-logo-band" not in (await cl.get("/fiyatlar")).text
        monkeypatch.setenv("N3_IYZICO_API_KEY", "a" * 20)
        monkeypatch.setenv("N3_IYZICO_SECRET_KEY", "b" * 20)
        get_settings.cache_clear()
        legal._CACHE.update(at=0.0, val=None)
        assert "PayTR ve iyzico" in (await cl.get("/fiyatlar")).text
    finally:
        get_settings.cache_clear()
