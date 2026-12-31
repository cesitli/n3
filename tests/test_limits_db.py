"""Meslek kisitlari uctan uca (107): sayfa acilir, randevu alinir, listede cikar; teklif, fiyat, sponsorlu yer, kampanya,
puan ve ucret kapalidir. Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
import re
import psycopg
import pytest

from tests.onayli import onayli
from tests.test_booking_db import SETUP as KUAFOR
from tests.test_booking_db import _as, _new_guest
from tests.test_booking_tools_db import _body, _free
from tests.test_flow_db import ADMIN, _to_pick, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
SETUP = {**KUAFOR, "business_name": "Örnek Hukuk Bürosu", "business_type": "avukat", "license_no": "Samsun Barosu 12345",
         "place": {"city": "Samsun", "district": "Atakum"},
         "services": [{"name": "Aile hukuku", "minutes": 30, "price_try": 1500}, {"name": "Kira hukuku", "minutes": 30}]}
SVC = {"services": ["Aile hukuku"]}


async def _page(cl, **extra):
    who = await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Avukatım, sayfa açıp randevu vermek istiyorum"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, **extra}, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return who, jid, r.json()["listing_id"]


async def test_lawyer_page_needs_the_registry_number_and_has_no_price(client):  # noqa: F811
    cl = client
    await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Avukatım, sayfa açıp randevu vermek istiyorum"})).json()["intent_id"]
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    lim = next(c for c in v["catalog"] if c["key"] == "avukat")["limits"]
    assert "price" in lim["closed"] and lim["why"] and lim["license"]["label"]
    bare = {k: x for k, x in SETUP.items() if k != "license_no"}
    assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": bare})).status_code == 200          # taslak kaydedilir
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": bare, "publish": True, "accept_terms": True})
    assert r.status_code == 422 and lim["license"]["label"].split()[-2] in r.text
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "intro": "İlk görüşme %50 indirimli"}, "publish": True, "accept_terms": True})
    assert r.status_code == 422
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    assert (await cl.get(f"/v1/jobs/{jid}/booking")).json()["setup"]["license_no"] == SETUP["license_no"]

    await _new_guest(cl)
    pub = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert pub["business"]["license"]["no"] == SETUP["license_no"] and "1500" not in str(pub)
    page = (await cl.get(f"/is/{lid}", follow_redirects=True)).text
    assert SETUP["license_no"] in page and "Fiyat sorulur" not in page and "teklif isteği" not in page


async def test_customer_gets_pages_and_an_appointment_not_quotes(client):  # noqa: F811
    cl = client
    owner, _, lid = await _page(cl)
    cust = await _new_guest(cl)
    iid = await _to_pick(cl, "Boşanma davası için usta bir avukat arıyorum")
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["phase"] == "pick_providers" and d["card"] is None and "randevu" in d["status"]
    assert not any("teklif" in s["label"] or "yayınla" in s["label"] for s in d["plan"])
    m = (await cl.get(f"/v1/jobs/{iid}/match")).json()
    assert m["visibility"]["closed"]["text"] and m["visibility"]["blocked"]
    assert any(p["listing_id"] == lid for p in m["booking_pages"]) and not m.get("sponsored")
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})).status_code in (403, 409, 422)
    r = await cl.post(f"/v1/intents/{iid}/providers", json={"contacts": [{"name": "Örnek Kişi", "phone": "0532 111 22 33"}]})
    assert r.status_code == 409

    day, t = await _free(cl, lid, "Aile hukuku")
    r = await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[0], **SVC))
    assert r.status_code == 200, r.text
    await _as(cl, owner)
    bid = r.json()["booking_id"]
    assert (await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})).status_code == 200
    with psycopg.connect(ADMIN, autocommit=True) as c:      # randevu bitti: baska meslekte puan sorulurdu
        c.execute("UPDATE core.bookings SET starts_at = now() - interval '1 day', ends_at = now() - interval '23 hours' WHERE id = %s", (bid,))
    await _as(cl, cust)
    r = await cl.post("/v1/reviews", json={"source": "booking", "source_id": bid, "rating": 5, "note": "İyi"})
    assert r.status_code == 409, r.text
    assert (await cl.get(f"/v1/listings/{lid}")).json()["listing"].get("reviews") is None
    me = (await cl.get("/v1/me")).json()
    assert not any(b.get("can_review") for b in me.get("bookings", []))


async def test_paid_and_priced_extras_are_closed(client):  # noqa: F811
    cl = client
    _, jid, lid = await _page(cl)
    fees = (await cl.get(f"/v1/jobs/{jid}/booking/fees", params={"type": "avukat"})).json()
    assert all(f.get("amount_kurus") is None and f.get("state") != "due" for f in fees.values() if isinstance(f, dict)), fees
    assert lid not in str((await cl.get("/v1/sponsored")).json()) and lid not in str((await cl.get("/v1/promos")).json())
    with psycopg.connect(ADMIN) as c:
        for table in ("sponsorships", "promotions", "reviews"):
            if c.execute("SELECT to_regclass(%s)", (f"core.{table}",)).fetchone()[0]:
                n = c.execute("SELECT count(*) FROM pg_trigger WHERE tgrelid = %s::regclass AND tgfoid = 'core.closed_guard'::regproc", (f"core.{table}",)).fetchone()[0]
                assert n == 1, table
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="meslek kisiti"):
            c.execute("""INSERT INTO core.promotions (owner_id, listing_id, title, kind, value, starts_at, ends_at)
                         SELECT owner_id, id, 'Deneme', 'percent', 10, now(), now() + interval '3 days' FROM core.nodes WHERE id = %s""", (lid,))


async def test_new_type_under_a_limited_parent_is_limited(client):  # noqa: F811
    """Yeni meslek yalniz kaydiyla kisitlanir: ust tur yeter, kod degismez."""
    with psycopg.connect(ADMIN) as c:
        got = c.execute("SELECT core.type_closed(ARRAY['avukat']), core.type_closed(ARRAY['kuafor'])").fetchone()
        assert "price" in got[0] and not got[1]
        c.execute("INSERT INTO core.nodes (kind, name, attributes, visibility, status) VALUES ('type','deneme_arabulucu','{\"parents\":[\"hukuk\"]}','public','active')")
        assert set(c.execute("SELECT core.type_closed(ARRAY['deneme_arabulucu'])").fetchone()[0]) == set(got[0])
        # Ustunun kapattigini alt tur kendi kaydiyla acar: uygulama ile veritabani ayni seyi soyler
        from app import catalog
        for t in catalog.current().trades:
            assert set(c.execute("SELECT core.type_closed(ARRAY[%s])", (t.key,)).fetchone()[0]) == catalog.closed_in(t.key), t.key
        assert "quote" not in catalog.closed_in("diyetisyen") and "price" in catalog.closed_in("diyetisyen")
        c.rollback()


@onayli("saglik-genel")
async def test_dietitian_can_be_asked_for_a_quote(client):  # noqa: F811
    """Diyetisyen arayan hem sayfalari gorur hem kisiye ozel teklif isteyebilir; sayfada fiyat yine yazmaz."""
    cl = client
    await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Diyetisyenim, sayfa açıp randevu vermek istiyorum"})).json()["intent_id"]
    setup = {**{k: v for k, v in SETUP.items() if k != "license_no"}, "business_name": "Örnek Beslenme", "business_type": "diyetisyen", "capabilities": ["booking", "quote"],
             "services": [{"name": "İlk görüşme", "minutes": 45, "price_try": 900}]}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    pub = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert "quote" in pub["business"]["capabilities"] and "900" not in re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}|\d{4}-\d\d-\d\d[T ][0-9:.+Z]+", "", str(pub))      # kimlik ve saat fiyat degildir
    await _new_guest(cl)
    iid = await _to_pick(cl, "Usta bir diyetisyen arıyorum")
    m = (await cl.get(f"/v1/jobs/{iid}/match")).json()
    assert not m["visibility"].get("closed") and any(p["listing_id"] == lid for p in m["booking_pages"])
    r = await cl.post(f"/v1/intents/{iid}/providers", json={"contacts": [{"name": "Örnek Kişi", "phone": "0532 111 22 33"}]})
    assert r.status_code == 200, r.text
