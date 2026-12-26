"""Sponsorlu yer (066) uctan uca: isletme kredisiyle gun satin alir; kaydi, konusu uyan baska kullanicinin
onerilerinde basta "Sponsorlu" etiketiyle ve nedeniyle gorunur, organik oneriler yerinde kalir; sahibine
gosterilmez; konu uymayan ise gosterilmez; gosterim ve tiklama sayilir. Fiyat burada n3_admin ile acilir
(uygulamada iki finans yoneticisi acar)."""
import json
import secrets

import psycopg
import pytest

from tests.test_credit_db import (  # noqa: F401  (fikstur)
    BILL,
    PH,
    SECRET,
    _verified,
    client,
)
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
DAY = 5000   # 50 TL / gun

SETUP = {
    "contact": {"phone": "0362 123 45 67"},
    "business_name": "Sponsor Kuaför", "business_type": "kuafor", "capabilities": ["booking"],
    "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}],
    "days": [1, 2, 3, 4, 5, 6, 7], "open": "08:00", "close": "22:00", "step": 30, "capacity": 1,
    "horizon_days": 14, "min_notice": 0, "place": {"city": "Samsun", "district": "ilkadım"},
}


@pytest.fixture
def price():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regclass('core.sponsorships')").fetchone()[0]:
            pytest.skip("066_sponsored.sql yuklu degil")
        c.execute("SET ROLE n3_admin")
        prev = c.execute("""SELECT status, attributes FROM core.nodes
                             WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day'""").fetchone()
        c.execute("""UPDATE core.nodes SET status = 'active',
                            attributes = attributes || jsonb_build_object('version', greatest(coalesce((attributes ->> 'version')::int, 0), 1),
                                                                          'rule', jsonb_build_object('kind', 'fixed', 'amount_kurus', %s::int))
                      WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day'""", (DAY,))
    yield DAY
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = %s, attributes = %s::jsonb
                      WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day'""",
                  (prev[0], json.dumps(prev[1])))


async def _topup(cl, kurus: int) -> None:
    from app.payments.fake import FakeAdapter
    r = await cl.post("/v1/credit/topup", json={"amount_kurus": kurus, "billing": BILL, "phone": PH, "accept_terms": True, "method": "card"})
    assert r.status_code == 200, r.text
    form = FakeAdapter(SECRET, "https://test").signed_form(r.json()["merchant_oid"], "success", kurus)
    assert (await cl.post("/v1/payments/callback/fake", data=form)).status_code == 200


async def _as(cl, cookie):
    cl.cookies.clear()
    cl.cookies.set("n3_oturum", cookie)
    return cl


async def test_sponsored_slot_bought_shown_and_counted(client, price):  # noqa: F811
    cl = client
    # Misafir kayit kuramaz ama sponsorlu ekrani acabilir: kaydi yok
    cl.cookies.clear()
    await _guest(cl)
    v = (await cl.get("/v1/sponsored")).json()
    assert v["installed"] and v["open"] and v["pages"] == [] and v["items"] == []

    # Isletme: dogrulanmis hesap, 250 TL kredi, yayindaki randevu sayfasi
    await _verified(cl)
    biz = cl.cookies.get("n3_oturum")
    await _topup(cl, 25000)
    name = f"Sponsor Kuaför {secrets.token_hex(3)}"
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "business_name": name}, "publish": True,
                                                         "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]

    v = (await cl.get("/v1/sponsored")).json()
    own = next(p for p in v["pages"] if p["listing_id"] == lid)
    assert v["open"] and own["price"]["day_kurus"] == DAY and own["price"]["day"] == "50 TL"
    assert lid in {p["listing_id"] for p in v["pages"]} and v["available_kurus"] == 25000
    key = secrets.token_hex(8)
    # gosterilen fiyat guncel degil: hicbir sey yazilmaz
    r = await cl.post("/v1/sponsored", json={"listing_id": lid, "days": 3, "expected_day_kurus": DAY + 1, "key": key})
    assert r.status_code == 409, r.text
    r = await cl.post("/v1/sponsored", json={"listing_id": lid, "days": 3, "expected_day_kurus": DAY, "key": key})
    assert r.status_code == 200, r.text
    v = r.json()
    sid = v["bought"]
    assert v["available_kurus"] == 25000 - 3 * DAY
    assert [(x["id"], x["days"], x["state"], x["paid"]) for x in v["items"]] == [(sid, 3, "live", "150 TL")]
    # ayni anahtar ikinci kez: ayni satin alma, ikinci harcama yok
    r = await cl.post("/v1/sponsored", json={"listing_id": lid, "days": 3, "expected_day_kurus": DAY, "key": key})
    assert r.json()["bought"] == sid and r.json()["available_kurus"] == 25000 - 3 * DAY
    # kredi yetmiyor: 402, yeni kayit yok
    r = await cl.post("/v1/sponsored", json={"listing_id": lid, "days": 30, "expected_day_kurus": DAY,
                                             "key": secrets.token_hex(8)})
    assert r.status_code == 402, r.text
    assert len((await cl.get("/v1/sponsored")).json()["items"]) == 1
    # Ekranda kredi harcamasi sponsorlu yer kalemiyle gorunur
    st = (await cl.get("/v1/credit")).json()["statement"]
    assert sum(1 for s in st if s["kind"] == "spend") == 3
    # Sahibine kendi kaydi sponsorlu gosterilmez, sayilmaz
    await cl.post("/v1/chat", json={"message": "Saç kesimi yaptırmak istiyorum", "new": True})
    mine = (await cl.get("/v1/home/suggestions")).json()["items"]
    assert not any(x.get("sponsored") for x in mine)
    assert (await cl.post(f"/v1/sponsored/{sid}/click")).json() == {"listing_id": lid}
    tools = (await cl.get("/v1/me/tools")).json()["tools"]
    assert any(t["href"] == "/one-cikar" for t in tools)

    # Baskasinin kaydi icin alinamaz
    cl.cookies.clear()
    await _verified(cl)
    await _topup(cl, 25000)
    r = await cl.post("/v1/sponsored", json={"listing_id": lid, "days": 1, "expected_day_kurus": DAY,
                                             "key": secrets.token_hex(8)})
    assert r.status_code == 422, r.text

    # Konusu uyan baska kullanici: basta, etiketli ve nedenli; tek kez
    cl.cookies.clear()
    await _guest(cl)
    await cl.post("/v1/chat", json={"message": "Saç kesimi yaptırmak istiyorum"})
    items = (await cl.get("/v1/home/suggestions")).json()["items"]
    assert items and items[0].get("sponsored") is True and items[0]["listing_id"] == lid, items
    assert items[0]["sponsorship_id"] == sid and "ödeme" in items[0]["why"]
    assert [x["listing_id"] for x in items].count(lid) == 1
    assert sum(1 for x in items if x.get("sponsored")) == 1
    assert (await cl.post(f"/v1/sponsored/{sid}/click")).json() == {"listing_id": lid}

    # Konusu uymayan is: sponsorlu yok
    cl.cookies.clear()
    await _guest(cl)
    await cl.post("/v1/chat", json={"message": "Evimin duvarlarını boyatmak istiyorum"})
    items = (await cl.get("/v1/home/suggestions")).json()["items"]
    assert not any(x.get("listing_id") == lid and x.get("sponsored") for x in items)

    # Sahip sayilari gorur: bir gosterim, bir tiklama (kendi tiklamasi haric)
    await _as(cl, biz)
    x = (await cl.get("/v1/sponsored")).json()["items"][0]
    assert (x["impressions"], x["clicks"]) == (1, 1)


async def test_sponsored_price_follows_listing_type(client, price):  # noqa: F811
    """Ust ture yazilan gun fiyati (070) alt turdeki kayda gecer ve satin almada islenir; fiyatsiz tur satilmaz."""
    def rule(amounts: dict) -> None:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            if not c.execute("SELECT to_regprocedure('core.sponsor_quote(uuid)')").fetchone()[0]:
                pytest.skip("070_price_by_type.sql yuklu degil")
            c.execute("SET ROLE n3_admin")
            c.execute("""UPDATE core.nodes SET attributes = attributes || jsonb_build_object('rule', %s::jsonb)
                          WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day'""",
                      (json.dumps({"kind": "by_key", "field": "type_key", "amounts": amounts, "default_kurus": None}),))

    cl = client
    rule({"kisisel_bakim": 2000})
    cl.cookies.clear()
    await _verified(cl)
    await _topup(cl, 25000)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "business_name": f"Tür {secrets.token_hex(3)}"},
                                                         "publish": True, "accept_terms": True})
    lid = r.json()["listing_id"]
    v = (await cl.get("/v1/sponsored")).json()
    assert v["open"] and next(p for p in v["pages"] if p["listing_id"] == lid)["price"]["day"] == "20 TL"
    body = {"listing_id": lid, "days": 3, "expected_day_kurus": 2000}
    r = await cl.post("/v1/sponsored", json={**body, "key": secrets.token_hex(8)})
    assert r.status_code == 200, r.text
    assert r.json()["available_kurus"] == 25000 - 3 * 2000
    # baska ture fiyat var, bu ture yok: ekranda fiyat gelmez, satin alma reddedilir, kredi dusmez
    rule({"arac": 2000})
    v = (await cl.get("/v1/sponsored")).json()
    assert v["open"] and next(p for p in v["pages"] if p["listing_id"] == lid)["price"] is None
    r = await cl.post("/v1/sponsored", json={**body, "key": secrets.token_hex(8)})
    assert r.status_code in (409, 422), r.text
    assert (await cl.get("/v1/sponsored")).json()["available_kurus"] == 25000 - 3 * 2000
