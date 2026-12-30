"""Kampanya (063) uctan uca: isletme indirim koyar; sayfa eski ve yeni fiyati gosterir; siparis ve randevu
kampanya fiyatiyla yazilir; duraklatilan kampanya uygulanmaz; baslamis kampanyanin indirimi degismez."""
import psycopg
import pytest

from app import promos
from tests.test_booking_db import _as, _new_guest
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")

SETUP = {
    "contact": {"phone": "0362 123 45 67"},
    "business_name": "Kampanya Kuaför", "business_type": "kuafor", "capabilities": ["booking", "order"],
    "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}, {"name": "Fön", "minutes": 30, "price_try": 150},
                 {"name": "Şampuan", "price_try": 200, "stock": 20}],
    "days": [1, 2, 3, 4, 5, 6, 7], "open": "08:00", "close": "22:00", "step": 30, "capacity": 1,
    "horizon_days": 14, "min_notice": 0, "place": {"city": "Samsun", "district": "ilkadım"},
}


@pytest.fixture(autouse=True)
def _needs_063():
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regclass('core.promotions')").fetchone()[0]:
            pytest.skip("063_promotions.sql yuklu degil")


def test_discount_math_matches_sql():
    assert promos.off(400, "percent", 15) == 60 and promos.off(150, "percent", 15) == 23   # 22.5 -> 23
    assert promos.off(100, "amount", 250) == 100 and promos.off(0, "percent", 10) == 0
    ps = [{"kind": "percent", "value": 10, "items": None, "title": "A"},
          {"kind": "amount", "value": 50, "items": ["Fön"], "title": "B"}]
    assert promos.best(ps, "Fön", 150) == (100, ps[1]) and promos.best(ps, "Saç kesimi", 400) == (360, ps[0])
    with psycopg.connect(ADMIN) as c:   # SQL ile ayni yuvarlama
        assert c.execute("SELECT round(150 * 15 / 100.0)::int").fetchone()[0] == 23


async def test_promo_applies_to_page_orders_and_bookings(client):  # noqa: F811
    cl = client
    biz = await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]

    v = (await cl.get("/v1/promos")).json()
    page = next(p for p in v["pages"] if p["listing_id"] == lid)
    assert {i["name"] for i in page["items"]} >= {"Saç kesimi", "Fön", "Şampuan"}
    # tutar indirimi fiyati gecemez; olmayan kalem kabul edilmez
    assert (await cl.post("/v1/promos", json={"listing_id": lid, "title": "Fazla", "kind": "amount", "value": 500,
                                              "items": ["Fön"], "days": 3})).status_code == 422
    assert (await cl.post("/v1/promos", json={"listing_id": lid, "title": "Yok", "kind": "percent", "value": 10,
                                              "items": ["Manikür"], "days": 3})).status_code == 422
    r = await cl.post("/v1/promos", json={"listing_id": lid, "title": "Yılbaşı", "kind": "percent", "value": 20, "days": 7})
    assert r.status_code == 200, r.text
    p1 = r.json()["id"]
    r = await cl.post("/v1/promos", json={"listing_id": lid, "title": "Fön günü", "kind": "amount", "value": 100,
                                          "items": ["Fön"], "days": 3})
    p2 = r.json()["id"]
    v = r.json()
    assert v["live"] == 2 and next(x for x in v["promos"] if x["id"] == p1)["text"].startswith("%20 indirim")

    # musteri sayfada kampanya fiyatini gorur (liste fiyati yaninda); en cok indirim veren uygulanir
    cust = await _new_guest(cl)
    face = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    offs = {o["name"]: o for o in face["business"]["offerings"]}
    assert (offs["Saç kesimi"]["price_try"], offs["Saç kesimi"]["list_price_try"]) == (320, 400)
    assert (offs["Fön"]["price_try"], offs["Fön"]["promo"]) == (50, "Fön günü")
    assert any(b["id"] == "promo" for b in face["screen"]["head"])

    # siparis kampanya fiyatiyla yazilir (istemciden fiyat alinmaz)
    r = await cl.post(f"/v1/listings/{lid}/order", json={"items": [{"name": "Şampuan", "qty": 2}], "delivery": "pickup",
                                                         "name": "Ayşe", "phone": "0532 111 22 33", "consent": True})
    assert r.status_code == 200, r.text
    oid = r.json().get("order_id") or r.json().get("id")
    # randevu: hizmet fiyati kampanyali
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).json()
    day = next(x["date"] for x in s["days"] if x["free"])
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()
    slot = next(x["time"] for x in s["slots"] if x["free"])
    r = await cl.post(f"/v1/listings/{lid}/book", json={"services": ["Saç kesimi"], "day": day, "time": slot,
                                                         "name": "Ayşe", "phone": "0532 111 22 33", "note": "", "consent": True})
    assert r.status_code == 200, r.text
    bid = r.json()["booking_id"]
    with psycopg.connect(ADMIN) as c:
        total, items = c.execute("SELECT total_try, items FROM core.shop_orders WHERE listing_id = %s ORDER BY created_at DESC LIMIT 1",
                                 (lid,)).fetchone()
        svc = c.execute("SELECT services FROM core.bookings WHERE id = %s", (bid,)).fetchone()[0]
    assert total == 320 and items[0]["list_price_try"] == 200 and items[0]["promo"]["title"] == "Yılbaşı", (oid, items)
    assert svc[0]["price_try"] == 320 and svc[0]["list_price_try"] == 400

    # sahibi getiriyi gorur; duraklatilan kampanya uygulanmaz; baslamis kampanyanin indirimi degismez
    await _as(cl, biz)
    v = (await cl.get("/v1/promos")).json()
    x = next(p for p in v["promos"] if p["id"] == p1)
    assert (x["uses"], x["discount_try"]) == (2, 80 + 80)
    assert (await cl.post(f"/v1/promos/{p1}", json={"action": "pause"})).json()["live"] == 1
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT price FROM core.promo_price(%s, 'Saç kesimi', 400)", (lid,)).fetchone() is None
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            c.execute("UPDATE core.promotions SET value = 50 WHERE id = %s", (p1,))
    r = await cl.post(f"/v1/promos/{p2}", json={"action": "end"})
    assert next(p for p in r.json()["promos"] if p["id"] == p2)["state"] == "ended"
    assert (await cl.post(f"/v1/promos/{p2}", json={"action": "resume"})).status_code == 404
    await _as(cl, cust)
    face = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert "promos" not in face and "list_price_try" not in {k for o in face["business"]["offerings"] for k in o}


async def test_promos_from_chat(client):  # noqa: F811
    """Kampanya sohbetten: indirimi kisi soyler, onaylayinca baslar; adiyla duraklatilir, bitirilir; olmayan kalem ve asiri indirim durur."""
    from uuid import UUID

    from app.assistant import actions
    from app.db.pool import owner_tx

    cl = client
    biz = await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})).status_code == 200
    with psycopg.connect(ADMIN) as c:
        me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (jid,)).fetchone()[0]

    async def iste(eylem: str, **args):
        async with owner_tx(me) as conn:
            return await actions.handle(conn, me, await actions.owner_pages(conn, me), [{"action": eylem, "args": args}])

    async def onayla(o) -> str:
        async with owner_tx(me) as conn:
            return (await actions.confirm(conn, me, UUID(o.blocks[0]["plan_id"]), True)).reply

    assert "kampanyan yok" in (await iste("promo.list")).reply
    for kotu in ({"value": 95, "unit": "percent"}, {"value": None}, {"value": 10, "items": ["Manikür"]}, {"value": 10, "days": 400}):
        o = await iste("promo.add", **kotu)
        assert "Yapamadım" in o.reply and not o.blocks, kotu
    o = await iste("promo.add", value=20, unit="percent", items=["fön"], days=5, title="Yılbaşı")
    assert o.blocks[0]["type"] == "plan" and "%20 indirim · Fön · 5 gün" in o.blocks[0]["steps"][0]
    assert (await cl.get("/v1/promos")).json()["promos"] == []                       # onaydan once baslamaz
    assert "başladı" in await onayla(o)
    assert "başladı" in await onayla(await iste("promo.add", value=10, unit="percent"))
    o = await iste("promo.list")
    assert {x["title"] for x in o.blocks[0]["data"]} == {"Yılbaşı", "%10 indirim"} and "2 kampanyan" in o.reply
    assert "hangi kampanya" in (await iste("promo.set", action="pause")).reply       # iki kampanya: sorulur
    r = (await cl.post("/v1/chat", json={"message": "kampanyalarım"})).json()       # sayfaya gondermeden, dugmeleriyle sohbette
    assert [b for b in r["screen"]["blocks"] if b["type"] == "promos"][0]["data"][0]["id"]
    r = (await cl.post("/v1/chat", json={"message": "gelir gider"})).json()
    assert "kayıt yok" in f"{r['reply']}{r['screen']}" and any(b.get("href") == "/gelir-gider" for b in r["screen"]["blocks"])
    assert "duraklattım" in await onayla(await iste("promo.set", promo="yılbaşı", action="pause"))
    assert "sürdürdüm" in await onayla(await iste("promo.set", action="resume"))     # duraklatilan tek
    assert "bitirdim" in await onayla(await iste("promo.set", promo="fön indirimi", action="end"))
    assert "Yapamadım" in (await iste("promo.set", promo="yılbaşı", action="end")).reply       # biten kampanya
    v = {p["title"]: p["state"] for p in (await cl.get("/v1/promos")).json()["promos"]}
    assert v == {"Yılbaşı": "ended", "%10 indirim": "live"}
    await _as(cl, biz)
