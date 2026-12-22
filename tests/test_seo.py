"""Arama motorlari (Anayasa 13.13): adres, dizine acilma karari, JSON-LD, duz HTML (veritabani gerekmez)."""
import json
import re
from uuid import UUID

import httpx
import pytest

from app import seo
from app.main import app
from app.web import render_ssr

LID = UUID("0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b")
BIZ = {"kind": "offer_booking", "search": True, "title": "Selin Kuaför", "type": "kuafor",
       "place": {"city": "Samsun", "district": "İlkadım"}}


@pytest.fixture
async def cl():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
        yield c


def test_slug_and_short_id():
    assert seo.slugify("Selin Kuaför", "İlkadım", "Samsun") == "selin-kuafor-ilkadim-samsun"
    assert seo.slugify("Ilgaz Berber", "Ilgaz", "Çankırı") == "ilgaz-berber-cankiri"   # tekrar eden sozcuk bir kez
    path = seo.path_for(LID, "Selin Kuaför", BIZ)
    assert path == "/is/selin-kuafor-ilkadim-samsun-0193a1b2c3d4"
    short = seo.parse_path(path.removeprefix("/is/"))
    assert short == "0193a1b2c3d4"
    lo, hi = seo.id_range(short)
    assert lo <= LID <= hi
    assert seo.parse_path("selin-kuafor") is None and seo.parse_path("../etc") is None


def test_only_consented_business_pages_are_indexable():
    assert seo.indexable(BIZ)
    assert not seo.indexable({**BIZ, "search": False})
    assert not seo.indexable({k: v for k, v in BIZ.items() if k != "search"})   # onaydan once yayinlanmis sayfa
    assert not seo.indexable({**BIZ, "unlisted": True})                         # ozel nitelikli rol
    assert not seo.indexable({"kind": "listing", "search": True})               # talep/ilan kaydi
    # ozel nitelikli rol ve talepler okunur adres almaz
    assert seo.path_for(LID, "Meclis", {**BIZ, "unlisted": True}) == f"/is/{LID}"
    assert seo.path_for(LID, "Araba", {"side": "supply"}) == f"/is/{LID}"


def _item(**kw):
    return {"title": "Selin Kuaför", "url": "https://test/is/selin-0193a1b2c3d4",
            "schema": seo.schema({**BIZ, "hours": {"days": [1, 2, 3], "open": "09:00", "close": "19:00"}}),
            "business": {"type_label": "Kuaför", "place": BIZ["place"], "capabilities": ["booking"],
                         "offerings": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}, {"name": "Fön"}],
                         "days_text": "Pazartesi - Çarşamba", "open": "09:00", "close": "19:00"}, **kw}


def test_json_ld_has_no_contact_and_only_declared_prices():
    d = json.loads(seo.json_ld(_item()))
    assert d["@type"] == "HairSalon" and d["address"] == {
        "@type": "PostalAddress", "addressCountry": "TR", "addressRegion": "Samsun", "addressLocality": "İlkadım"}
    assert d["makesOffer"][0]["price"] == 400 and "price" not in d["makesOffer"][1]
    assert d["openingHoursSpecification"][0]["dayOfWeek"] == ["Monday", "Tuesday", "Wednesday"]
    assert "telephone" not in d and "email" not in d and "streetAddress" not in d["address"]
    assert "aggregateRating" not in d   # yorum yok
    few = json.loads(seo.json_ld(_item(reviews={"avg": 5.0, "count": 2})))
    assert "aggregateRating" not in few   # en az 3 dogrulanmis yorum
    ok = json.loads(seo.json_ld(_item(reviews={"avg": 4.66, "count": 3})))
    assert ok["aggregateRating"]["ratingValue"] == 4.7


def test_json_ld_cannot_close_script_tag():
    s = seo.json_ld(_item(title="</script><script>alert(1)</script>"))
    assert "<" not in s and json.loads(s)["name"].startswith("</script>")


def test_title_and_description_fit():
    assert seo.title(_item()) == "Selin Kuaför – İlkadım/Samsun"   # tur adda geciyor: tekrar yok
    d = seo.description(_item())
    assert d.startswith("Selin Kuaför (İlkadım, Samsun). Saç kesimi, Fön.") and "online randevu" in d
    assert len(seo.description(_item(title="x" * 300))) <= seo.DESC_MAX
    assert len(seo.title(_item(title="Uzun " * 40))) <= seo.TITLE_MAX


def test_ssr_escapes_and_keeps_links_on_site():
    html = render_ssr({"head": [{"type": "header", "id": "h", "text": "<b>Ad</b>", "subtitle": "Kuaför"},
                                {"type": "facts", "id": "f", "rows": [{"k": "Konum", "v": "Samsun / İlkadım"}]}],
                       "blocks": [{"type": "links", "id": "l", "title": "İlanları", "items": [
                           {"href": "/is/abc", "label": "Bir"}, {"href": "https://kotu.example", "label": "Dış"}]}]})
    assert "<h1>&lt;b&gt;Ad&lt;/b&gt;</h1>" in html and "<dd>Samsun / İlkadım</dd>" in html
    assert 'href="/is/abc"' in html and "kotu.example" not in html
    assert render_ssr({}) == ""


def test_ssr_lists_the_forms_instead_of_empty_headings():
    html = render_ssr({"blocks": [{"type": "booking", "id": "b", "title": "Randevu al"}, {"type": "message", "id": "m", "title": "Mesaj bırak"},
                                  {"type": "links", "id": "l", "title": "İlanları", "items": [{"href": "/is/abc", "label": "Bir"}]}]})
    assert "yapabileceklerin</h2><ul><li>Randevu al</li><li>Mesaj bırak</li></ul><h2>İlanları</h2><ul><li>" in html
    assert html.count("<h2>") == 2


async def test_robots_and_home(cl):
    r = await cl.get("/robots.txt")
    assert r.status_code == 200 and "Disallow: /v1/" in r.text and "Allow: /is/" in r.text
    assert re.search(r"^Sitemap: .+/sitemap\.xml$", r.text, re.MULTILINE)
    home = await cl.get("/")
    assert '<meta name="robots" content="index, follow">' in home.text and "x-robots-tag" not in home.headers
    for path in ("/panelim", "/stok", "/yonetim", "/is/abc"):
        r = await cl.get(path)
        assert '<meta name="robots" content="noindex">' in r.text and r.headers["x-robots-tag"] == "noindex", path


@pytest.mark.parametrize("bad", [
    "Selin Kuaför 0532 111 22 33 arayın",          # telefon
    "Selin Kuaför www.selin.com",                  # baglanti
    "Selin Kuaför selin@ornek.com",                # e-posta
    "Selin Kuaför saç kesimi 400 TL",              # fiyat
    "Selin Kuaför <b>indirim</b>",                 # HTML
    "kısa",                                        # uzunluk
])
def test_search_title_is_checked_by_core(bad):
    with pytest.raises(ValueError):
        seo.check_title(bad)


def test_search_text_ok_and_rule_fallback():
    assert seo.check_title("  Selin Kuaför –  İlkadım'da kuaför ") == "Selin Kuaför – İlkadım'da kuaför"
    ctx = seo.suggestion_context("Selin Kuaför", "Kuaför", {"city": "Samsun", "district": "İlkadım"},
                                 ["Saç kesimi", "Fön"], ["booking"], "Pazartesi - Cumartesi 09:00-19:00", None)
    assert "telefon" not in json.dumps(ctx) and ctx["yapilabilenler"] == ["online randevu"]
    r = seo.rule_text(ctx)
    assert r["by"] == "rule" and r["title"] == "Selin Kuaför – İlkadım/Samsun"
    assert seo.check_description(r["description"]) == r["description"]


def test_owner_text_wins_over_rule():
    x = _item(schema={**seo.schema({**BIZ, "seo": {"title": "Selin Kuaför – İlkadım", "description": "D" * 50}})})
    assert seo.title(x) == "Selin Kuaför – İlkadım" and seo.description(x) == "D" * 50


def test_directory_paths():
    from app import directory
    assert directory.part("İlkadım") == "ilkadim" and directory.part("kuru_temizleme") == "kuru-temizleme"
    assert directory.path("Samsun", "İlkadım", "kuafor") == "/samsun/ilkadim/kuafor"
    assert directory.path("Samsun", None, "kuafor") == "/samsun/kuafor"
    city, district, t = directory.resolve("samsun", "ilkadim", "kuafor")
    assert (city, district, t.key) == ("Samsun", "İlkadım", "kuafor")
    assert directory.resolve("samsun", None, "kuafor")[1] is None
    assert directory.resolve("samsun", "yok", "kuafor") is None and directory.resolve("x", "ilkadim", "kuafor") is None


async def test_directory_unknown_is_404(cl):
    r = await cl.get("/samsunx/ilkadim/kuafor")
    assert r.status_code == 404 and r.headers["x-robots-tag"] == "noindex"
    assert (await cl.get("/samsunx/kuafor")).status_code == 404
    # aramaya kapali tur (ozel nitelikli: kamu gorevi) giris sayfasi da acmaz; tanimi katalogdadir
    assert (await cl.get("/samsun/meclis-uyesi")).status_code == 404


def test_search_policy_comes_from_catalog():
    from app import catalog, directory
    assert catalog.search_policy("muhtar") == "never" and catalog.search_policy("kuafor") == "default"
    # adi ozel nitelikli konuya isaret eden tur, tanimda acikca acilmadikca kapali kalir
    catalog._extra["psikolog_t"] = catalog.Type(key="psikolog_t", label="Psikolog", tier="shared")
    try:
        assert catalog.search_policy("psikolog_t") == "never"
    finally:
        catalog._extra.pop("psikolog_t")
    assert catalog.search_policy("spor") == "default"   # "sağlıklı yaşam": tanimda acikca default
    keys = {t.key for t in directory.page_types()}
    assert "elektrik" in keys and "konut" in keys and not keys & {"kamu_sivil", "muhtar", "meclis_uyesi"}


def test_starts_come_from_type_routes_and_journeys():
    from app import catalog, directory
    s = directory.starts(catalog.get("elektrik"), "Samsun", "İlkadım")
    assert [x["journey"] for x in s] == ["get_service"]   # hazir hizmeti yok: randevu dugmesi yok
    assert s[0]["text"] == "Samsun İlkadım bölgesinde elektrikçi için teklif almak istiyorum"
    assert {x["journey"] for x in directory.starts(catalog.get("kuafor"), "Samsun", None)} == {"get_service", "booking"}
    assert {x["journey"] for x in directory.starts(catalog.get("konut"), "Samsun", None)} == {"buy", "rent", "sell_asset"}


def test_llms_txt_lists_entry_pages():
    from app.web import llms_txt
    t = llms_txt()
    assert "/<il>/<ilçe>/<iş-türü>" in t and "/<il>/elektrik" in t and "meclis" not in t.lower()


def test_title_skips_other_and_repeated_type():
    b = {"type_label": "Nail art", "place": {"city": "Samsun", "district": "İlkadım"},
         "offerings": [{"name": "Kalıcı oje"}]}
    assert seo.title({"title": "nail art", "business": b}) == "Nail art – İlkadım/Samsun"
    other = {**b, "type_label": "Diğer", "offerings": [{"name": "Dijital ajans"}]}
    assert seo.title({"title": "Çeşitli Ajans", "business": other}) == "Çeşitli Ajans – Dijital ajans, İlkadım/Samsun"
    assert seo.title({"title": "ilkadım berber", "business": {**b, "type_label": "Berber"}}).startswith("İlkadım berber –")


async def test_home_has_intro_title_and_site_data(cl):
    r = await cl.get("/")
    assert "<title>Usta, hizmet ve ilan için teklif topla · Çeşitli İlanlar</title>" in r.text
    assert 'class="home-intro"' in r.text and '"@type": "WebSite"' in r.text and '"@type": "Organization"' in r.text
    other = await cl.get("/panelim")
    assert 'class="home-intro"' not in other.text and '"@type": "WebSite"' not in other.text
