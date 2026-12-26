"""Isletme randevu sayfasi uctan uca (005_bookings.sql yuklu test veritabani gerekir).

Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL). 005 yuklu degilse testler atlanir.
"""
import httpx
import psycopg
import pytest

from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture(autouse=True)
def _needs_005():
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regclass('core.bookings')").fetchone()[0]:
            pytest.skip("005_bookings.sql yuklu degil")


SETUP = {
    "contact": {"phone": "0362 123 45 67"},
    "business_name": "Deneme Kuaför", "business_type": "kuafor",
    "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}, {"name": "Fön", "minutes": 30}],
    "days": [1, 2, 3, 4, 5, 6, 7], "open": "08:00", "close": "22:00", "break": {"from": "12:00", "to": "13:00"},
    "step": 30, "capacity": 1, "horizon_days": 14, "min_notice": 0,
    "place": {"city": "Samsun", "district": "ilkadım", "neighborhood": "Kale"},
}


async def _as(cl, cookie):
    cl.cookies.clear()
    cl.cookies.set("n3_oturum", cookie)
    return cl


async def _new_guest(cl):
    cl.cookies.clear()
    await _guest(cl)
    return cl.cookies.get("n3_oturum")


async def test_salon_offers_bookable_appointments(client):  # noqa: F811
    from app.main import app
    cl = client
    biz = await _new_guest(cl)

    # 1) "randevu verecegim" talep degil: randevu sayfasi isi (rakip isletme listesi yok, model cagrilmaz)
    r = await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    assert r.status_code == 200, r.text
    jid = r.json()["intent_id"]
    assert r.json()["card"] is None and "randevu" in r.json()["reply"]
    d = (await cl.get(f"/v1/jobs/{jid}")).json()
    assert d["route"] == "offer_booking" and d["phase"] == "setup" and d["suggest_offer_booking"] is False
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert v["setup"]["business_type"] == "kuafor" and not v["published"] and v["terms_needed"]
    # sabit liste yok: yalniz bu isletmenin turu, addan bulunanlar ve Diger
    assert [c["key"] for c in v["catalog"]] == ["kuafor", "diger"]
    # Ayni cumle tekrar yazilirsa ayni is acilir
    assert (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"] == jid

    # 2) dogrulama: kapanis acilistan once, bilinmeyen tur, mahalle yanlis
    bad = {**SETUP, "close": "07:00"}
    assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": bad})).status_code == 422
    assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "business_type": "x"}})).status_code == 422
    assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "place": {
        "city": "Samsun", "district": "İlkadım", "neighborhood": "Yok Böyle"}}})).status_code == 422

    # 3) yayin: sartlar onaylanmadan olmaz
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True})
    assert r.status_code == 412
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    from app import seo
    assert r.json()["url"] == f"https://test/is/deneme-kuafor-ilkadim-samsun-{seo.short_id(lid)}"
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert v["published"] and v["setup"]["place"]["district"] == "İlkadım"
    assert (await cl.get(f"/v1/jobs/{jid}")).json()["phase"] == "booking_live"

    # 4) herkese acik yuz: hizmetler ve saatler, telefon/kimlik yok
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as bot:
        pub = (await bot.get(f"/v1/listings/{lid}")).json()["listing"]
        assert pub["booking"]["services"][0] == {"name": "Saç kesimi", "minutes": 30, "price_try": 400}
        assert "owner_id" not in pub
        # eski adres okunur adrese kalici yonlenir (sorgu korunur)
        old = await bot.get(f"/is/{lid}?ajan=booking")
        assert old.status_code == 301
        slug = f"/is/deneme-kuafor-ilkadim-samsun-{seo.short_id(lid)}"
        assert old.headers["location"] == slug + "?ajan=booking"
        page = await bot.get(slug)
        assert page.status_code == 200
        assert "Randevu" in page.text and "Deneme Kuaför" in page.text
        # arama motoru (Anayasa 13.13): onayli sayfa dizine acik, sunucuda duz HTML ve JSON-LD; yalniz sayfadaki telefon
        assert '<meta name="robots" content="index, follow">' in page.text
        assert '<article id="ssr"' in page.text and "<h1>Deneme Kuaför</h1>" in page.text
        assert '"@type": "HairSalon"' in page.text and '"addressLocality": "İlkadım"' in page.text
        assert f'<link rel="canonical" href="https://test{slug}">' in page.text
        assert "+90" not in page.text.replace("+903621234567", "") and "0532" not in page.text
        assert (await bot.get(f"/is/baska-ad-{seo.short_id(lid)}")).headers["location"] == slug
        assert (await bot.get("/is/yok-000000000000")).status_code == 404
        assert f"https://test{slug}" in (await bot.get("/sitemap.xml")).text
        s = (await bot.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi|Fön"})).json()
        assert s["minutes"] == 60 and s["days"] and s["slots"]
        assert all(not ("12:00" <= x["time"] < "13:00") for x in s["slots"])  # ogle arasi
        assert "11:30" not in [x["time"] for x in s["slots"]]  # 60 dk araya tasar
        assert (await bot.get(f"/v1/listings/{lid}/slots", params={"services": "Masaj"})).status_code == 422

    # 5) musteri randevu ister
    cust = await _new_guest(cl)
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).json()
    day = next(x["date"] for x in s["days"] if x["free"])
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()
    slot = next(x["time"] for x in s["slots"] if x["free"])
    body = {"services": ["Saç kesimi"], "day": day, "time": slot, "name": "Ayşe", "phone": "0532 111 22 33",
            "note": "", "consent": True}
    r = await cl.post(f"/v1/listings/{lid}/book", json=body)
    assert r.status_code == 200, r.text
    bid = r.json()["booking_id"]
    # ayni saat artik dolu (kapasite 1, bekleyen istek saati tutar)
    s2 = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()
    assert next(x for x in s2["slots"] if x["time"] == slot)["free"] is False
    # kurala uymayan saat reddedilir (istemci sureyi/saati belirleyemez)
    r = await cl.post(f"/v1/listings/{lid}/book", json={**body, "time": "12:15"})
    assert r.status_code == 422

    other = await _new_guest(cl)
    r = await cl.post(f"/v1/listings/{lid}/book", json={**body, "name": "Can", "phone": "0533 111 22 33"})
    assert r.status_code == 409  # cifte randevu yok

    # 6) isletme gorur ve onaylar
    await _as(cl, biz)
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    req = next(b for b in v["requests"] if b["id"] == bid)
    assert req["status"] == "pending" and req["contact"]["phone"] == "+905321112233" and req["price_try"] == 400
    assert "1 randevu isteği" in (await cl.get(f"/v1/jobs/{jid}")).json()["plan"][-1]["label"]
    assert (await cl.get("/v1/me")).json()["booking_requests"] == 1
    me, rol = (await cl.get("/v1/me")).json(), next(j for j in (await cl.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == jid)["role_key"]
    assert me["starters"] and set(me["role_starters"]) == {rol}      # hizli isler sayfanin rolundedir
    r = await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    assert (await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": False})).status_code == 409

    # 7) musteri durumu gorur; isletmenin numarasini gormez
    await _as(cl, cust)
    mine = (await cl.get("/v1/bookings")).json()["bookings"]
    assert mine[0]["status"] == "confirmed" and mine[0]["business"] == "Deneme Kuaför" and "contact" not in mine[0]
    # baskasi bu randevuya dokunamaz
    await _as(cl, other)
    assert (await cl.post(f"/v1/bookings/{bid}/cancel")).status_code == 404
    # musteri iptal eder, saat bosalir
    await _as(cl, cust)
    assert (await cl.post(f"/v1/bookings/{bid}/cancel")).json()["status"] == "cancelled"
    s3 = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()
    assert next(x for x in s3["slots"] if x["time"] == slot)["free"] is True

    # 8) musterinin kendi talebinde "Randevu al": ayni is turu ve ilde yayindaki sayfa onerilir
    r = await cl.post("/v1/chat", json={"message": "Saçımı kestireceğim"})
    cid = r.json()["intent_id"]
    await cl.post(f"/v1/jobs/{cid}/place", json={"city": "Samsun", "district": "İlkadım", "neighborhood": "kale"})
    m = (await cl.get(f"/v1/jobs/{cid}/match")).json()
    assert any(p["listing_id"] == lid and not p["own"] for p in m["booking_pages"])
    # isletme sahibinin kendi talebinde kendi sayfasi da gorunur ("Senin sayfan"), ama kendine randevu alamaz
    await _as(cl, biz)
    r = await cl.post("/v1/chat", json={"message": "Saçımı kestireceğim"})
    oid = r.json()["intent_id"]
    await cl.post(f"/v1/jobs/{oid}/place", json={"city": "Samsun", "district": "İlkadım"})
    own = (await cl.get(f"/v1/jobs/{oid}/match")).json()["booking_pages"]
    assert any(p["listing_id"] == lid and p["own"] for p in own)
    assert (await cl.post(f"/v1/listings/{lid}/book", json=body)).status_code == 404
    await _as(cl, cust)

    # 9) isletme sayfayi kapatir: musaitlik ve istek kapanir
    await _as(cl, biz)
    assert (await cl.post(f"/v1/jobs/{jid}/booking/off")).json()["published"] is False
    await _as(cl, cust)
    assert (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).status_code == 404
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as bot:
        gone = await bot.get(slug)   # kapanan sayfanin okunur adresi: bulunamadi, dizinden duser
        assert gone.status_code == 404 and "noindex" in gone.headers.get("x-robots-tag", "")
        assert slug not in (await bot.get("/sitemap.xml")).text


async def test_clinic_owner_gets_a_page_and_patients_book(client):  # noqa: F811
    """Diş kliniğinin sahibi hasta sanilmaz: riza karti cikmaz, sayfa kurulur, yayinlanir, hasta randevu ister.
    Hastanin kendi cumlesi riza istemeye devam eder."""
    await _new_guest(client)
    r = (await client.post("/v1/chat", json={"message": "Dişim ağrıyor, diş kliniğinden randevu almak istiyorum"})).json()
    assert r["intent_id"] is None and r["multi"]["pending"][0]["category"] == "health"

    await _new_guest(client)
    r = (await client.post("/v1/chat", json={"message": "Diş kliniğim var, hastalarıma randevu vermek istiyorum"})).json()
    assert r["multi"] is None and r["intent_id"], r
    jid = r["intent_id"]
    d = (await client.get(f"/v1/jobs/{jid}")).json()
    assert d["route"] == "offer_booking" and d["phase"] == "setup"
    svc = "Kanal tedavisi"
    setup = {**SETUP, "business_name": "Deneme Diş Kliniği", "business_type": "diger", "services": [{"name": svc, "minutes": 30}]}
    r = await client.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]

    await _new_guest(client)
    s = (await client.get(f"/v1/listings/{lid}/slots", params={"services": svc})).json()
    day = next(x["date"] for x in s["days"] if x["free"])
    s = (await client.get(f"/v1/listings/{lid}/slots", params={"services": svc, "day": day})).json()
    r = await client.post(f"/v1/listings/{lid}/book", json={
        "services": [svc], "day": day, "time": next(x["time"] for x in s["slots"] if x["free"]), "name": "Ayşe",
        "phone": "0532 111 22 33", "note": "", "consent": True})
    assert r.status_code == 200, r.text


async def test_search_consent_controls_indexing(client):  # noqa: F811
    """Arama onayi (13.13): sahibi kapatirsa sayfa acik kalir ama dizine kapanir ve site haritasindan cikar."""
    from app import seo
    from app.main import app
    cl = client
    await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Berber dükkanım için randevu vereceğim"})).json()["intent_id"]
    setup = {**SETUP, "business_name": "Gizli Berber", "business_type": "berber", "search": False}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    slug = f"/is/gizli-berber-ilkadim-samsun-{seo.short_id(lid)}"
    assert (await cl.get(f"/v1/jobs/{jid}/booking")).json()["setup"]["search"] is False
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as bot:
        page = await bot.get(slug)
        assert page.status_code == 200 and "Gizli Berber" in page.text
        assert '<meta name="robots" content="noindex">' in page.text and "application/ld+json" not in page.text
        assert slug not in (await bot.get("/sitemap.xml")).text
        # model basligi ve aciklamayi onerir (hicbir sey yazilmaz); cekirdek denetler
        r = await cl.post(f"/v1/jobs/{jid}/booking/seo", json={"setup": setup})
        assert r.status_code == 200, r.text
        sug = r.json()
        assert sug["by"] == "model" and "Gizli Berber" in sug["title"] and len(sug["description"]) <= 155
        bad = {**setup, "search": True, "seo_title": "Gizli Berber 0532 111 22 33"}
        assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": bad, "publish": True})).status_code == 422
        # sahibi acar ve oneriyi onaylar: dizine girer, baslik onun onayladigi metin
        ok = {**setup, "search": True, "seo_title": sug["title"], "seo_description": sug["description"]}
        r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": ok, "publish": True})
        assert r.status_code == 200, r.text
        page = await bot.get(slug)
        assert '<meta name="robots" content="index, follow">' in page.text
        assert slug in (await bot.get("/sitemap.xml")).text
        import html as _html
        assert f"<title>{_html.escape(sug['title'])} · Çeşitli İlanlar</title>" in page.text
        assert (await cl.get(f"/v1/jobs/{jid}/booking")).json()["setup"]["seo_title"] == sug["title"]


async def test_misrouted_request_can_become_booking_page(client):  # noqa: F811
    cl = client
    await _new_guest(cl)
    # Eski yol: talep olarak acilmis is (model 'booking' dedi). Is sayfasi cevirmeyi onerir.
    from app.places import areas  # noqa: F401
    r = await cl.post("/v1/chat", json={"message": "Kuaförden randevu almak istiyorum"})
    jid = r.json()["intent_id"]
    assert (await cl.get(f"/v1/jobs/{jid}")).json()["suggest_offer_booking"] is False
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.intents SET constraints = jsonb_set(constraints, '{first_message}',
                     '"Kuaför salonum için randevu vereceğim"') WHERE id = %s""", (jid,))
    d = (await cl.get(f"/v1/jobs/{jid}")).json()
    assert d["suggest_offer_booking"] is True
    assert (await cl.post(f"/v1/jobs/{jid}/booking/convert")).status_code == 200
    d = (await cl.get(f"/v1/jobs/{jid}")).json()
    assert d["route"] == "offer_booking" and d["phase"] == "setup" and not d["suggest_offer_booking"]
    assert (await cl.get(f"/v1/jobs/{jid}/match")).json()["local"] is None  # rakip listesi yok


async def test_places_all_districts_neighborhoods_and_locate(client):  # noqa: F811
    cl = client
    await _new_guest(cl)
    cities = (await cl.get("/v1/places")).json()["cities"]
    assert len(cities) == 81
    ds = [d["name"] for d in (await cl.get("/v1/places", params={"city": "Samsun"})).json()["districts"]]
    assert "İlkadım" in ds and "Terme" in ds and len(ds) == 17
    ns = (await cl.get("/v1/places", params={"city": "Samsun", "district": "İlkadım"})).json()["neighborhoods"]
    assert any(n["name"] == "Kale" for n in ns)
    r = await cl.post("/v1/places/locate", json={"lat": 41.2867, "lon": 36.33})
    assert r.status_code == 200 and r.json()["place"]["district"] == "İlkadım"
    assert (await cl.post("/v1/places/locate", json={"lat": 48.1, "lon": 11.5})).status_code == 404


async def test_booking_page_reaches_customer_in_other_district(client):  # noqa: F811
    """Salon Canik'te, musteri talebi Atakum'da (ayni il): sayfa 'Randevu al' ile gelir; genel oneri listesinde
    de randevu sayfasi olarak isaretlidir (Ilgileniyorum degil)."""
    from tests.test_flow_db import _to_pick
    cl = client
    await _new_guest(cl)
    r = await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    jid = r.json()["intent_id"]
    setup = {**SETUP, "business_name": "Çeşitli kuaför",
             "place": {"city": "Samsun", "district": "Canik", "neighborhood": "Hasköy"}}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    await _new_guest(cl)
    cid = await _to_pick(cl, "Saçımı kestireceğim")
    m = (await cl.get(f"/v1/jobs/{cid}/match")).json()
    assert any(p["listing_id"] == lid for p in m["booking_pages"]), m["booking_pages"]
    for x in m["suggestions"]:
        if x["listing_id"] == lid:
            assert x["booking"] is True


async def test_directory_page_lists_only_consented_pages(client):  # noqa: F811
    """Giris sayfasi (13.13): kayit olmasa da acilir ve isi baslatir; yalniz arama onayli sayfalari listeler.
    Ilce sayfasi kayit yokken dizine girmez, bir kayitla girer; il sayfasi her zaman dizindedir."""
    import uuid

    from app.main import app
    cl = client
    ilce = "Atakum"   # bu testin kendi ilcesi (diger testlerin sayfalari karismasin)
    tag = uuid.uuid4().hex[:6]
    made = []

    async def biz(name, search=True):
        await _new_guest(cl)
        jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
        setup = {**SETUP, "business_name": name, "search": search, "place": {"city": "Samsun", "district": ilce}}
        r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
        assert r.status_code == 200, r.text
        made.append(r.json()["url"])
        return jid

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as bot:
        assert (await bot.get("/samsun/yokboyle/kuafor")).status_code == 404
        assert (await bot.get("/samsun/atakum/yokboyle")).status_code == 404
        # hic kayit yok: sayfa yine acilir, isi baslatan dugmeler vardir, dizine girmez ama baglantilari izlenir
        empty = await bot.get("/sinop/gerze/elektrik")
        assert empty.status_code == 200 and '<meta name="robots" content="noindex, follow">' in empty.text
        assert 'data-start="Sinop Gerze bölgesinde elektrikçi için teklif almak istiyorum"' in empty.text
        assert 'href="/sinop/elektrik"' in empty.text
        city = await bot.get("/sinop/elektrik")
        assert city.status_code == 200 and '<meta name="robots" content="index, follow">' in city.text
        assert 'href="/sinop/gerze/elektrik"' in city.text and '"@type": "Service"' in city.text
        # iki parcali adres baska sayfalari ezmez
        assert (await bot.get("/robots.txt")).status_code == 200

        await biz(f"Gizli {tag}", search=False)
        page = await bot.get("/samsun/atakum/kuafor")
        assert f"Gizli {tag}" not in page.text
        await biz(f"Bir {tag}")
        page = await bot.get("/samsun/atakum/kuafor")
        assert page.status_code == 200 and f"Bir {tag}" in page.text
        assert '<meta name="robots" content="index, follow">' in page.text
        assert '"@type": "ItemList"' in page.text and '<link rel="canonical" href="https://test/samsun/atakum/kuafor">' in page.text
        assert 'data-journey="booking"' in page.text
        smap = (await bot.get("/sitemap.xml")).text
        assert "/samsun/atakum/kuafor<" in smap and "/sinop/elektrik<" in smap and "/sinop/gerze/elektrik<" not in smap
        # ust tur de giris sayfasidir (kuafor -> kisisel bakim) ve il sayfasi ilcedekileri de listeler
        assert f"Bir {tag}" in (await bot.get("/samsun/atakum/kisisel-bakim")).text
        assert f"Bir {tag}" in (await bot.get("/samsun/kuafor")).text
        # isletme sayfasindan giris sayfasina baglanti
        one = await bot.get(made[-1].removeprefix("https://test"))
        assert 'href="/samsun/atakum/kuafor"' in one.text


async def test_live_page_edits_go_to_draft_until_published(client):  # noqa: F811
    """Yayindaki sayfada degisiklik once taslaga yazilir: musteri yayina alinana kadar eski sayfayi gorur."""
    cl = client
    await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    setup = {**SETUP, "business_name": "Taslak Kuaför"}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    assert (await cl.get(f"/v1/jobs/{jid}/booking")).json()["draft"] is None

    edit = {**setup, "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 450}, {"name": "Fön", "minutes": 30},
                                  {"name": "Boya", "minutes": 60, "price_try": 900}]}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": edit, "draft": True})
    assert r.status_code == 200, r.text
    ch = r.json()["draft"]["changes"]
    assert {"op": "~", "label": "Saç kesimi", "detail": "400 TL → 450 TL"} in ch
    assert {"op": "+", "label": "Boya", "detail": "60 dk · 900 TL"} in ch
    # canli sayfa degismedi; sahibin formu taslakla dolar
    live = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["business"]["offerings"]
    assert [(o["name"], o.get("price_try")) for o in live] == [("Saç kesimi", 400), ("Fön", None)]
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert [s["name"] for s in v["setup"]["services"]] == ["Saç kesimi", "Fön", "Boya"] and len(v["draft"]["changes"]) == 2

    # onizleme: formdaki hal, yayindaki yoldan kurulur; hicbir sey yazilmaz
    r = await cl.post(f"/v1/jobs/{jid}/booking/preview", json={"setup": edit})
    assert r.status_code == 200, r.text
    x = r.json()["listing"]
    assert x["preview"] is True and x["screen"]["blocks"]
    assert [(o["name"], o.get("price_try")) for o in x["business"]["offerings"]][2] == ("Boya", 900)

    # vazgec: taslak atilir
    assert (await cl.post(f"/v1/jobs/{jid}/booking/discard", json={})).status_code == 200
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert v["draft"] is None and len(v["setup"]["services"]) == 2

    # yayina al: taslak canliya gecer, taslak kapanir
    await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": edit, "draft": True})
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": edit, "publish": True})
    assert r.status_code == 200, r.text
    live = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["business"]["offerings"]
    assert [o["name"] for o in live] == ["Saç kesimi", "Fön", "Boya"]
    assert (await cl.get(f"/v1/jobs/{jid}/booking")).json()["draft"] is None


async def test_owner_can_open_search_with_one_tap(client):  # noqa: F811
    """Onaysiz yayindaki sayfa (13.13): panelde uyari, sayfada tek dokunusla acilir ve site haritasina girer."""
    from app import seo
    from app.main import app
    cl = client
    await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    setup = {**SETUP, "business_name": "Sonra Açan Kuaför", "search": False}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    assert (await cl.get(f"/v1/jobs/{jid}/booking")).json()["search_on"] is False
    screen = (await cl.get("/v1/me")).json()["screen"]
    alert = next(b for b in screen["blocks"] if b["id"].startswith("a_search_"))
    assert "Google'da görünmüyor" in alert["text"] and alert["href"] == f"/is/{jid}"
    r = await cl.post(f"/v1/jobs/{jid}/booking/search", json={"on": True})
    assert r.status_code == 200 and r.json()["search"] is True
    assert (await cl.get(f"/v1/jobs/{jid}/booking")).json()["search_on"] is True
    assert not any(b["id"].startswith("a_search_") for b in (await cl.get("/v1/me")).json()["screen"]["blocks"])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as bot:
        path = f"/is/sonra-acan-kuafor-ilkadim-samsun-{seo.short_id(lid)}"
        assert '<meta name="robots" content="index, follow">' in (await bot.get(path)).text
        assert path in (await bot.get("/sitemap.xml")).text
        await cl.post(f"/v1/jobs/{jid}/booking/search", json={"on": False})
        assert '<meta name="robots" content="noindex">' in (await bot.get(path)).text
