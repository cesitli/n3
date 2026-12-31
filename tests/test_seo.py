"""Arama motorlari: adres, dizine acilma karari, JSON-LD, duz HTML (veritabani gerekmez)."""
import contextlib
import json
import re
import time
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
    from app.db import pool
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
        yield c
    await pool.close_pool()   # ana sayfa denklemi veritabanina bakar: havuz bu testin dongusunde kalmasin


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
    konut = {x["journey"]: x["text"] for x in directory.starts(catalog.get("konut"), "Samsun", None)}
    assert konut == {"buy": "Samsun bölgesinde ev almak istiyorum", "rent": "Samsun bölgesinde kiralık ev arıyorum",
                     "sell_asset": "Samsun bölgesinde evimi satmak istiyorum"}   # turun kendi cumleleri (say)
    # alim-satim kalibi tur adiyla kurulmaz: cumlesi olmayan islem dugmesi de cikmaz
    assert "sell_asset" not in {x["journey"] for x in directory.starts(catalog.get("konaklama"), "Samsun", None)}


def test_llms_txt_lists_entry_pages():
    from app import equation, llms
    d = {"actors": [{"key": "kisi", "label": "Kişi"}], "journeys": equation.journeys(), "types": []}
    t = llms.index(d, {"occupation": 184, "product_class": 5824})
    assert "Kim × Rol × Ne × İşlem = Sonuç" in t and "- Hizmet almak" in t and "/<il>/<ilçe>/<iş-türü>" in t
    assert "/llms/meslekler.txt): 184 kayıt" in t and "/llms-full.txt" in t
    tur = llms.turler()
    assert "/<il>/elektrik" in tur and "ev almak istiyorum" in tur and "meclis" not in tur.lower()


def test_llms_dictionaries_render():
    from app import llms
    m = llms.meslekler([{"key": "esnaf_a", "label": "Ağaç işleri"}],
                       [{"key": "esnaf_a02", "label": "Kerestecilik", "parents": ["esnaf_a"], "nace": {"16.11.01": "Kereste imalatı"}}])
    assert "### Ağaç işleri" in m and "- Kerestecilik: Kereste imalatı" in m
    u = llms.urunler([{"key": "b", "scheme": "cpa", "code": "01.1", "label": "Bitkiler", "parent": "a"},
                      {"key": "a", "scheme": "cpa", "code": "01", "label": "Tarım", "parent": "cpa_a"}])
    assert "- Tarım\n  - Bitkiler" in u
    a = llms.aktorler([{"key": "yari_kurum", "label": "Yarı kurum"}, {"key": "kooperatif", "label": "Kooperatif", "parents": ["yari_kurum"]},
                       {"key": "koop_x", "label": "Konut yapı kooperatifi", "parents": ["kooperatif"]}])
    assert a == "- Yarı kurum\n  - Kooperatif\n    - Konut yapı kooperatifi"


async def test_home_has_intro_title_and_site_data(cl):
    """Ana sayfa: baslik ve aciklama sitenin tek taniminda, duz HTML hali denklemin sozluk satirlari."""
    from app import equation
    r = await cl.get("/")
    assert f"<title>{equation.title()} · Çeşitli İlanlar</title>" in r.text
    assert 'class="eq-ssr"' in r.text and "<summary>Bütün türler, işlemler ve iller</summary>" in r.text and 'href="/samsun"' in r.text
    assert "nasıl çalışır" not in r.text.lower() and 'class="home-intro"' not in r.text
    assert '"@type": "WebSite"' in r.text and '"@type": "Organization"' in r.text
    other = await cl.get("/panelim")
    assert 'class="eq-ssr"' not in other.text and '"@type": "WebSite"' not in other.text


def test_site_description_is_the_assistant():
    """Tanim asistani ve sonucu soyler, tek bir isleme daraltmaz ve Google'da kesilmeyecek uzunluktadir."""
    from app import equation
    d = equation.description()
    said = (equation.title() + " " + d).lower()
    assert "asistan" in said and "sonuca" in said and "takip" in said
    assert not [x["start"] for x in equation.journeys() if x["start"] and x["start"].lower() in said]
    assert len(d) <= seo.DESC_MAX and len(f"{equation.title()} · Çeşitli İlanlar") <= seo.TITLE_MAX


def _landing(city, district, key):
    from app import catalog
    return {"city": city, "district": district, "type": catalog.get(key), "items": [], "posts": []}


def test_landing_words_follow_the_intent():
    """Giris sayfasinin basligi ve aciklamasi turun yollarindaki fiillerle: hizmette fiyat, kuaforde randevu,
    konutta alim, satim ve kira; hicbiri ortadan kesilmez."""
    from app import directory
    from app.places.tr import IL
    title = lambda k: directory.title(_landing("Sakarya", None, k)).lower()
    assert "fiyat al" in title("temizlik") and "randevu" not in title("temizlik")
    assert title("kuafor").index("randevu al") < title("kuafor").index("fiyat al")
    assert "satın al" in title("konut") and "kirala" in title("konut") and "randevu" not in title("konut")
    assert "alıcı bul" in directory.description(_landing("Samsun", None, "otomobil"))
    assert directory.description(_landing("Gaziantep", None, "temizlik")).startswith("Gaziantep'te temizlik firması mı arıyorsun?")
    for t in directory.page_types():
        texts = [(directory.country_title(t), directory.country_description(t))]
        texts += [(directory.title(d), directory.description(d)) for d in (_landing(c, None, t.key) for c in IL.values())]
        for head, desc in texts:
            assert len(head) <= seo.TITLE_MAX and len(desc) <= seo.DESC_MAX and "…" not in head + desc, (head, desc)


def test_landing_description_names_the_firms_without_phones():
    """Aciklamada sayfadaki firmalarin adi vardir: once kendi sayfasini acan; telefon yazili ad atlanir, cumle kesilmez."""
    from app import directory
    d = {**_landing("Gaziantep", None, "temizlik"), "items": [{"name": "Pırıl Temizlik"}],
         "guide": [{"name": n, "phone": "+905364279849"} for n in ("Halıcı 0536 427 98 49", "Duru Halı Yıkama", "Asil Halı")]}
    t = directory.description(d)
    assert "Pırıl Temizlik, Duru Halı Yıkama" in t and "0536" not in t and "+90" not in t and "fiyat iste" in t
    d["guide"] = [{"name": "Uzun " * 40}]
    d["items"] = []
    assert directory.description(d) == directory.description(_landing("Gaziantep", None, "temizlik"))


def test_new_action_brings_its_own_words():
    """Fiil listesi kodda degil: sozluge eklenen islemin sozleri basliga girer; sozu yoksa dugme adi kullanilir,
    eski veritabani kaydinda yoksa tohumdan gelir."""
    import dataclasses

    from app import catalog, directory
    cur = catalog.current()
    base = cur.journeys["get_service"]
    hire = dataclasses.replace(base, key="hire", start="{tur} arıyorum", start_label="Eleman ara", search={"order": 0, "verbs": ["aday bul", "işe al"]})
    t = dataclasses.replace(cur.types["temizlik"], routes=frozenset({"hire"}), say={"hire": "temizlikçi arıyorum"})
    try:
        catalog.set_current(dataclasses.replace(cur, journeys={**cur.journeys, "hire": hire}))
        d = {**_landing("Samsun", None, "temizlik"), "type": t}
        assert directory.title(d).endswith("Aday Bul, İşe Al")
        catalog.set_current(dataclasses.replace(cur, journeys={**cur.journeys, "hire": dataclasses.replace(hire, search={})}))
        assert directory.title(d).endswith("Eleman Ara")
    finally:
        catalog.set_current(None)
    old = {f: getattr(base, f) for f in catalog._JOURNEY_FIELDS} | {"start": base.start, "start_label": "Teklif topla"}
    assert catalog.build({"journey": [("get_service", old)]}, "db", fallback=cur).journeys["get_service"].search == base.search
    own = old | {"search": {"verbs": ["usta bul"]}}
    assert catalog.build({"journey": [("get_service", own)]}, "db", fallback=cur).journeys["get_service"].search == {"verbs": ["usta bul"]}


def test_turkish_suffixes():
    from app.places.tr import locative, question
    assert [locative(x) for x in ("Samsun", "Gaziantep", "İzmir", "Muş", "Bingöl", "Iğdır")] == \
        ["Samsun'da", "Gaziantep'te", "İzmir'de", "Muş'ta", "Bingöl'de", "Iğdır'da"]
    assert [question(x) for x in ("kuaför", "temizlik firması", "konut", "elektrikçi")] == ["mü", "mı", "mu", "mi"]


def test_equation_rows_come_from_dictionaries():
    from app import actions, equation
    on = {"state": "closed", "on_platform": True}
    js = {x["key"]: x for x in equation.journeys({"quote_selected": {"label": "Gelen bir teklifi seçtim", **on},
                                                  "agreed_platform": {"label": "Platformdan biriyle anlaştım", **on},
                                                  "plan_made": {"label": "Plan yapıldı", **on},
                                                  "need_met": {"label": "İhtiyaç karşılandı", **on}})}
    assert js["get_service"]["start"] == "Teklif topla"
    # her islem kendi sonucunu gosterir: hicbiri bos ya da baskasiyla ayni degil, hepsi islemin kaydindan
    assert len({x["result"] for x in js.values()}) == len(js) and None not in {x["result"] for x in js.values()}
    assert all(x["result"] == actions.get(k).result and x["results"] == [x["result"]] for k, x in js.items())
    assert "offer_booking" in js and "order" not in js          # yalniz sohbetten baslayan islemler
    tops = {x["key"]: x for x in equation.type_tree()}
    assert "ev_hizmetleri" in tops and "elektrik" in {k["key"] for k in tops["ev_hizmetleri"]["kids"]}
    assert "kamu_sivil" not in tops
    assert next(k["label"] for k in tops["ev_hizmetleri"]["kids"] if k["key"] == "ilaclama") == "İlaçlama"   # Turkce buyuk harf


def test_type_is_written_once_in_the_flat_list():
    """Iki ust ture bagli tur (giyim) duz listede bir kez yazilir; dokunarak secerken iki yoldan da bulunur."""
    from app import directory, equation
    tree = equation.type_tree()
    both = [k["key"] for t in tree for k in t["kids"]]
    assert len(both) > len(set(both))
    flat = [k["key"] for t in equation.type_list(tree) for k in t["kids"]]
    assert len(flat) == len(set(flat)) and set(flat) == set(both)
    html = equation.render({"actors": [], "types": tree, "journeys": []})
    assert all(html.count(f'href="{directory.country_path(k)}"') == 1 for k in flat)


def test_live_guess_is_a_hint_without_model():
    from app import equation
    g = equation.guess("Kombim su akıtıyor İlkadım Samsun")
    assert g["type"]["key"] == "isitma" and g["place"] == {"city": "Samsun", "district": "İlkadım"}
    assert "get_service" in g["journeys"]
    assert equation.guess("Arabamı satmak istiyorum")["journey"]["key"] == "sell_asset"
    assert equation.guess("a") == {}


def test_examples_are_shuffled_and_from_dictionaries():
    import random

    from app import equation
    a, b = equation.examples(rng=random.Random(1)), equation.examples(rng=random.Random(2))
    assert len(a) == 4 and a != b and all(x[0].isupper() for x in a + b)
    assert not any("/" in x for x in a + b)
    pool = set()
    for i in range(500):
        pool.update(equation.examples(limit=80, rng=random.Random(i)))
    assert "Ev almak istiyorum" in pool and "Elektrikçi için teklif almak istiyorum" in pool
    for bad in ("Emlakçı almak istiyorum", "Konaklama satmak istiyorum", "Kiralık gömlek arıyorum", "Giyim almak istiyorum"):
        assert bad not in pool, bad


def test_indexnow_sends_only_site_urls_with_a_key(monkeypatch):
    from app import indexnow
    from app.config import get_settings
    monkeypatch.setenv("N3_INDEXNOW_KEY", "")
    get_settings.cache_clear()
    assert indexnow.payload(["https://cesitliilanlar.com/is/x"]) is None           # anahtar yok: kapali
    monkeypatch.setenv("N3_INDEXNOW_KEY", "abc12345")
    monkeypatch.setenv("N3_PUBLIC_BASE_URL", "https://cesitliilanlar.com")
    get_settings.cache_clear()
    try:
        body = indexnow.payload(["https://cesitliilanlar.com/is/x", "https://baska.example/y"])
        assert body == {"host": "cesitliilanlar.com", "key": "abc12345",
                        "keyLocation": "https://cesitliilanlar.com/abc12345.txt", "urlList": ["https://cesitliilanlar.com/is/x"]}
    finally:
        get_settings.cache_clear()


async def test_city_hub_links_entry_pages_and_is_not_indexed(cl):
    r = await cl.get("/samsun")
    assert r.status_code == 200 and 'href="/samsun/elektrik"' in r.text and "noindex, follow" in r.text
    assert (await cl.get("/yokboyle")).status_code == 404 and (await cl.get("/v1/yok")).status_code == 404


async def test_country_type_page_links_all_cities(cl):
    """Turun ulke sayfasi (/turkiye/elektrik): il belirtmeyen arama icin dizinde; 81 ilin giris sayfasina baglanir.
    Ana sayfadaki tur adlari bu sayfaya link verir."""
    r = await cl.get("/turkiye/elektrik")
    assert r.status_code == 200 and '<meta name="robots" content="index, follow">' in r.text
    assert 'href="/samsun/elektrik"' in r.text and r.text.count('href="/') >= 81 and "Elektrikçi – Türkiye" in r.text
    assert (await cl.get("/turkiye/yok-boyle-tur")).status_code == 404
    assert (await cl.get("/turkiye/meclis")).status_code == 404   # ozel nitelikli tur sayfasi yok
    home = await cl.get("/")
    assert 'href="/turkiye/elektrik"' in home.text


def test_title_skips_other_and_repeated_type():
    b = {"type_label": "Nail art", "place": {"city": "Samsun", "district": "İlkadım"}, "offerings": [{"name": "Kalıcı oje"}]}
    assert seo.title({"title": "nail art", "business": b}) == "Nail art – İlkadım/Samsun"
    other = {**b, "type_label": "Diğer", "offerings": [{"name": "Dijital ajans"}]}
    assert seo.title({"title": "Çeşitli Ajans", "business": other}) == "Çeşitli Ajans – Dijital ajans, İlkadım/Samsun"
    assert seo.title({"title": "ilkadım berber", "business": {**b, "type_label": "Berber"}}).startswith("İlkadım berber –")


def test_page_with_own_heading_keeps_one_h1():
    """Sayfanin kendi basligi varsa ana ekran sloganı h1 olmaz: sayfada tek h1 kalir."""
    from app.web import page
    own = page("index.html", body="<article><h1>Samsun elektrikçi</h1></article>").body.decode()
    assert own.count("<h1") == 1 and 'class="hero"' in own
    bare = page("index.html").body.decode()
    assert bare.count("<h1") == 1


async def test_versioned_static_is_cached_long(cl):
    r = await cl.get("/static/chat.js?v=abc")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    r = await cl.get("/static/chat.js")
    assert "immutable" not in r.headers.get("cache-control", "")


@pytest.mark.parametrize("old, new", [
    ("/yozgat/bogazliyan-belediyesi/oto", "/yozgat/bogazliyan/oto"),     # kurum adi ilce yerine yazilmis
    ("/istanbul/etiler/kuafor", "/istanbul/besiktas/kuafor"),            # semt kendi ilcesine
    ("/istanbul/eyup/kuafor", "/istanbul/eyupsultan/kuafor"),            # kisa ve eski yazim
    ("/hatay/samandagi/kuafor", "/hatay/samandag/kuafor"),
    ("/istanbul/istanbuk/tirnak", "/istanbul/tirnak"),                   # il adi yanlis yazilmis
    ("/istanbul/turkiye/tirnak", "/istanbul/tirnak"),
    ("/bursa/fatih/ozel-ders", "/bursa/ozel-ders"),                      # baska ilin ilcesi
    ("/kirklareli/ergene/organizasyon", "/kirklareli/organizasyon"),
    ("/shop", "/turkiye/urun"), ("/listings?limit=5", "/turkiye/gayrimenkul"), ("/emlakci-ol", "/turkiye/emlak"),   # eski site
])
async def test_wrong_place_and_old_addresses_go_to_the_right_page(cl, old, new):
    r = await cl.get(old)
    assert r.status_code == 301 and r.headers["location"] == new


async def test_unknown_addresses_stay_not_found(cl, monkeypatch):
    monkeypatch.setattr("app.api.routes.anon_tx", _no_db)      # rehberde gecen yer adi test_flow_db.py'de denenir
    monkeypatch.setattr("app.places.search._AREAS", (time.monotonic(), []))
    for p in ("/samsun/yokboyleyer/elektrik", "/istanbul/istanbuk/yokboyletur", "/yokil/fatih/elektrik", "/samsun/xy/elektrik",
              "/uyeler/biri/profile", "/product-category/ilan-kategori", "/aktivite"):
        assert (await cl.get(p)).status_code == 404, p


async def test_landing_says_temporary_when_the_database_is_away(cl, monkeypatch):
    """Veritabani kisa sure yanit vermezse 503: 404 denirse Google var olan sayfayi dizinden siler."""
    import psycopg

    from app import directory

    async def away(*_a):
        raise psycopg.OperationalError("yok")
    monkeypatch.setattr(directory, "page_data", away)
    monkeypatch.setattr("app.api.routes.anon_tx", _no_db)
    for p in ("/samsun/ilkadim/elektrik", "/samsun/elektrik"):
        r = await cl.get(p)
        assert r.status_code == 503 and r.headers["retry-after"] and "Sayfa şu an açılamadı" in r.text
        assert r.headers["cache-control"] == "no-store"


@contextlib.asynccontextmanager
async def _no_db():
    yield None
