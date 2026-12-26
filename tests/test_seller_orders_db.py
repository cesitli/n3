"""Urun ilanindan siparis uctan uca (Anayasa 7.21, 13.16 d; 114): dogrulanmamis satici siparis almaz, alici once saticiyi ve
toplami gorur, IBAN onaydan once hic gitmez, cayma ve iade siparisin icinden, adet ilan degisince korunur."""
import json

import psycopg
import pytest

from tests.test_booking_db import _as, _new_guest
from tests.test_edit_db import _cons, _node
from tests.test_flow_db import ADMIN, client  # noqa: F401
from tests.test_listing_face_db import _clothes, _p
from tests.test_listing_text_db import _view
from tests.test_org_badges_db import _admin
from tests.test_order_address_db import ADRES, _q

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")

IBAN = "TR330006100519786457841326"
SATICI = {"title": "Deneme Giyim Ltd. Şti.", "tax_office": "19 Mayıs", "tax_no": "1234567890", "phone": "0362 111 22 33",
          "address": "Deneme Mahallesi Örnek Sokak No 5", "city": "Samsun", "district": "Atakum", "iban": IBAN,
          "holder": "Deneme Giyim Ltd. Şti.", "consent": True}
AYAR = {"on": True, "stock": 3, "ship_days": 2, "delivery": [{"kind": "pickup"}, {"kind": "cargo", "fee_try": 90}]}


async def _seller(cl, status: int = 200, **more) -> dict:
    r = await cl.post("/v1/me/seller", json={**SATICI, **more})
    assert r.status_code == status, r.text
    return r.json()


async def _shop(cl, **setup) -> tuple[str, str, str, str]:
    """Yayinda, saticisi dogrulanmis bir urun ilani: (oturum, is, ilan, hesap)."""
    biz = await _new_guest(cl)
    iid = await _clothes(cl)
    await _p(cl, iid, noun="Tişört")
    await _p(cl, iid, price=450)
    await _seller(cl)
    owner = str(_q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0])
    _q("UPDATE core.sellers SET live = draft, draft = NULL, status = 'active' WHERE owner_id = %s", owner)
    r = await cl.post(f"/v1/jobs/{iid}/order", json={**AYAR, **setup})
    assert r.status_code == 200, r.text
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})).status_code == 200
    return biz, iid, _cons(iid)["listing_id"], owner


async def _face(cl, lid) -> dict:
    return (await cl.get(f"/v1/listings/{lid}")).json()["listing"]


async def _buy(cl, lid, status=200, **more):
    face = await _face(cl, lid)
    body = {"items": [{"name": face["order"]["items"][0]["name"], "qty": 1}], "delivery": "cargo", "name": "Ayşe Yılmaz",
            "phone": "0532 111 22 33", "consent": True, "address": ADRES, "choice": {"beden": "M"}, "total_try": 540, **more}
    r = await cl.post(f"/v1/listings/{lid}/order", json={k: v for k, v in body.items() if v is not None})
    assert r.status_code == status, r.text
    return r.json()


async def _do(cl, oid, action, status=200, **more):
    r = await cl.post(f"/v1/orders/{oid}", json={"action": action, **more})
    assert r.status_code == status, r.text
    return r.json()


async def _mine(cl, oid) -> dict:
    return next(o for o in (await cl.get("/v1/bookings")).json()["orders"] if o["id"] == oid)


async def _incoming(cl, iid, oid) -> dict:
    return next(o for o in (await _view(cl, iid))["order"]["orders"] if o["id"] == oid)


async def test_unverified_seller_takes_no_order(client):  # noqa: F811
    cl = client
    biz = await _new_guest(cl)
    iid = await _clothes(cl)
    await _p(cl, iid, noun="Tişört")
    v = await _view(cl, iid)
    assert v["order"]["on"] is False and v["order"]["seller"]["state"] == "none" and v["order"]["price"] is None
    assert (await cl.post(f"/v1/jobs/{iid}/order", json=AYAR)).status_code == 409           # fiyat yazilmamis
    await _p(cl, iid, price=450)
    assert (await cl.post(f"/v1/jobs/{iid}/order", json={**AYAR, "delivery": []})).status_code == 422
    assert (await cl.post(f"/v1/jobs/{iid}/order", json={**AYAR, "delivery": [{"kind": "drone"}]})).status_code == 409
    assert (await cl.post(f"/v1/jobs/{iid}/order", json=AYAR)).status_code == 200
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})).status_code == 200
    lid = _cons(iid)["listing_id"]
    assert "order" not in await _face(cl, lid) and (await cl.get(f"/v1/listings/{lid}/seller")).status_code == 404

    for bad in ({"tax_no": "1234567891"}, {"tax_no": "12345678901"}, {"iban": "TR330006100519786457841327"}, {"address": "ev"},
                {"title": "Bak www.ornek.com"}, {"phone": "123"}):
        await _seller(cl, 422, **bad)
    assert (await _seller(cl))["state"] == "pending"
    assert "order" not in await _face(cl, lid)                                               # onay bekliyor: hala kapali
    owner = str(_q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0])

    await _new_guest(cl)
    r = await cl.post(f"/v1/admin/sellers/{owner}", json={"action": "accept", "reason": "Vergi kaydı eşleşti"})
    assert r.status_code in (403, 404)
    jid = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    _admin(str(_q("SELECT owner_id FROM core.intents WHERE id = %s", jid)[0][0]))
    row = next(x for x in (await cl.get("/v1/admin")).json()["sellers"] if x["id"] == owner)
    assert row["status"] == "pending" and IBAN not in json.dumps(row) and SATICI["title"] in json.dumps(row, ensure_ascii=False)
    r = await cl.post(f"/v1/admin/sellers/{owner}", json={"action": "accept", "reason": "Vergi kaydı eşleşti"})
    assert r.status_code == 200, r.text
    face = await _face(cl, lid)
    assert face["order"]["seller"] == {"title": SATICI["title"], "verified": True}
    assert _q("SELECT count(*) FROM core.admin_log WHERE action = 'seller.accept' AND target_id = %s", owner)[0][0] == 1

    # unvan degisikligi yeniden onay ister, o arada eskisi gecerli; eskisine donerse onay gerekmez
    await _as(cl, biz)
    out = await _seller(cl, title="Yeni Giyim Ltd. Şti.")
    assert out["state"] == "pending" and out["open"] and out["live_title"] == SATICI["title"]
    face = await _face(cl, lid)
    assert face["order"]["seller"]["title"] == SATICI["title"] and any("14 gün" in t["v"] for t in face["order"]["terms"])
    assert (await _seller(cl))["state"] == "active"


async def test_buyer_sees_seller_total_and_iban_only_after_accept(client):  # noqa: F811
    cl = client
    biz, iid, lid, owner = await _shop(cl)
    cust = await _new_guest(cl)
    raw = (await cl.get(f"/v1/listings/{lid}")).text
    face = json.loads(raw)["listing"]
    assert IBAN not in raw and SATICI["address"] not in raw and "0362" not in raw              # herkese acik kayitta yok
    assert {"Kargo", "İade", "İade kargosu"} <= {t["k"] for t in face["order"]["terms"]}
    head = {b["type"]: b for b in [*face["screen"]["head"], *face["screen"]["blocks"]]}
    assert head["product"]["opens"] == "order" and SATICI["title"] in head["product"]["seller"]["title"] and "message" in head
    s = await cl.get(f"/v1/listings/{lid}/seller")
    assert SATICI["address"] in s.text and IBAN not in s.text and s.headers["cache-control"] == "no-store"

    # secenek eksik, toplam gorulmemis ya da eski: siparis olusmaz
    await _buy(cl, lid, 422, choice={})
    await _buy(cl, lid, 422, choice={"beden": "XXL"})
    await _buy(cl, lid, 409, total_try=None)
    await _buy(cl, lid, 409, total_try=450)
    assert not _q("SELECT 1 FROM core.shop_orders WHERE listing_id = %s", lid)
    oid = (await _buy(cl, lid))["order_id"]
    o = await _mine(cl, oid)
    assert o["choice"] == "Beden: M" and o["total_try"] == 540 and "pay" not in o and o["seller"]["title"] == SATICI["title"]
    assert IBAN not in (await cl.get("/v1/bookings")).text
    assert (await cl.get("/v1/me")).status_code == 200

    await _as(cl, biz)
    scr = json.dumps((await cl.get("/v1/me")).json(), ensure_ascii=False)
    assert f"/is/{iid}" in scr and "sipariş isteği" in scr                                     # panelde ilanin isine baglanti
    assert (await _incoming(cl, iid, oid))["status"] == "pending"
    await _do(cl, oid, "accept")
    row = await _incoming(cl, iid, oid)
    assert row["can_mark_paid"] and row["paid"] is False and "pay" not in row

    await _as(cl, cust)
    assert (await _mine(cl, oid))["pay"] == {"iban": IBAN, "holder": SATICI["holder"], "amount_try": 540}
    await _do(cl, oid, "paid", 404)                                                            # odemeyi yalniz satici isaretler
    await _as(cl, biz)
    await _do(cl, oid, "paid")
    await _as(cl, cust)
    o = await _mine(cl, oid)
    assert o["paid"] and "pay" not in o
    for table in ("core.events", "core.jobs", "core.nodes", "core.intents"):
        assert not _q(f"SELECT 1 FROM {table} t WHERE t::text LIKE %s", f"%{IBAN}%"), table

    # iptal edilen odenmis siparis: para iadesi saticinin isaretiyle kapanir
    await _do(cl, oid, "cancel")
    await _as(cl, biz)
    assert (await _incoming(cl, iid, oid))["can_refund"]
    await _do(cl, oid, "refunded")
    await _as(cl, cust)
    assert (await _mine(cl, oid))["refunded"] is True


async def test_withdrawal_and_return_close_with_one_result(client):  # noqa: F811
    cl = client
    biz, iid, lid, _ = await _shop(cl)
    cust = await _new_guest(cl)
    oid = (await _buy(cl, lid))["order_id"]
    await _do(cl, oid, "withdraw", 409)                                                        # onaylanmamis: iptal yeter
    await _as(cl, biz)
    await _do(cl, oid, "shipped", 409, carrier="Yurtiçi Kargo", tracking="1234567")            # once onay
    await _do(cl, oid, "accept")
    await _do(cl, oid, "shipped", 422, carrier="Yurtiçi Kargo", tracking="")
    await _do(cl, oid, "shipped", carrier="Yurtiçi Kargo", tracking="123 4567")
    assert (await _incoming(cl, iid, oid))["can_ship"]                                         # yanlis numara duzeltilebilir
    await _as(cl, cust)
    o = await _mine(cl, oid)
    assert o["shipment"]["carrier"] == "Yurtiçi Kargo" and o["shipment"]["no"] == "1234567" and not o["can_cancel"]
    await _do(cl, oid, "cancel", 409)                                                          # kargodaki siparis iptal edilmez, iade edilir
    await _do(cl, oid, "shipped", 404, carrier="Yurtiçi Kargo", tracking="999999")
    await _as(cl, biz)
    await _do(cl, oid, "fulfill")
    await _as(cl, cust)
    assert (await _mine(cl, oid))["can_return"] == ["withdraw", "return"]
    _q("UPDATE core.shop_orders SET decided_at = now() - interval '15 days' WHERE id = %s", oid)
    assert (await _mine(cl, oid))["can_return"] == ["return"]                                  # cayma suresi doldu, kusurlu mal iadesi durur
    r = await cl.post(f"/v1/orders/{oid}", json={"action": "withdraw"})
    assert r.status_code == 409 and "Cayma süresi" in r.json()["detail"]
    _q("UPDATE core.shop_orders SET decided_at = now() - interval '2 days' WHERE id = %s", oid)
    await _do(cl, oid, "withdraw", note="Olmadı, 0532 999 88 77")
    await _do(cl, oid, "withdraw", 409)
    await _do(cl, oid, "return_drop")
    await _do(cl, oid, "return", note="Dikişi sökük")
    await _as(cl, biz)
    row = await _incoming(cl, iid, oid)
    assert row["return"]["kind"] == "fault" and row["return"]["note"] == "Dikişi sökük" and row["can_refund"]
    assert not _q("SELECT 1 FROM core.shop_orders WHERE return_req::text LIKE '%%999%%'")
    await _do(cl, oid, "return_reject", 422)                                                   # gerekcesiz red olmaz
    await _do(cl, oid, "return_reject", note="Ürün giyilmiş ve yıkanmış")
    await _do(cl, oid, "return_reject", 409, note="Bir daha yazıyorum")
    await _as(cl, cust)
    o = await _mine(cl, oid)
    assert o["return"]["rejected"] and "giyilmiş" in o["return"]["why"] and not o["can_drop_return"]
    await _do(cl, oid, "return_reject", 404, note="Ben satıcı değilim")
    await _as(cl, biz)
    await _do(cl, oid, "refunded")                                                             # fikrini degistirip iadeyi tamamlar
    assert (await _incoming(cl, iid, oid))["status"] == "returned"
    await _do(cl, oid, "refunded", 409)
    assert _q("SELECT voided_at IS NOT NULL FROM core.cash_outcomes WHERE source = 'order' AND ref_id = %s", oid)[0][0]
    await _new_guest(cl)
    await _do(cl, oid, "return", 404)


async def test_stock_survives_edits_and_republish(client):  # noqa: F811
    cl = client
    biz, iid, lid, owner = await _shop(cl, delivery=[{"kind": "pickup"}], exempt="custom")
    face = await _face(cl, lid)
    assert any("cayma hakkı yok" in t["v"] for t in face["order"]["terms"])
    await _new_guest(cl)
    oid = (await _buy(cl, lid, delivery="pickup", address=None, total_try=450))["order_id"]
    await _as(cl, biz)
    await _do(cl, oid, "accept")
    assert (await _incoming(cl, iid, oid))["status"] == "accepted"
    await _p(cl, iid, price=400)
    assert _node(lid)["order"]["items"][0] == {"name": "Kadın tişört", "price_try": 400, "unit": "adet", "stock": 2}
    assert (await _view(cl, iid))["order"]["setup"]["stock"] == 2
    for on in (False, True):
        assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": on})).status_code == 200
    lid2 = _cons(iid)["listing_id"]
    assert lid2 != lid and _node(lid2)["order"]["items"][0]["stock"] == 2
    assert (await _incoming(cl, iid, oid))["status"] == "accepted"                             # eski ilanin siparisi isin altinda durur
    await cl.post(f"/v1/jobs/{iid}/order", json={**AYAR, "stock": 9})
    assert _node(lid2)["order"]["items"][0]["stock"] == 9
    await cl.post(f"/v1/jobs/{iid}/order", json={"on": False})
    assert "order" not in _node(lid2)
    await cl.post(f"/v1/jobs/{iid}/order", json=AYAR)
    _q("UPDATE core.sellers SET draft = live, live = NULL, status = 'revoked' WHERE owner_id = %s", owner)
    assert "order" not in await _face(cl, lid2)                                                # onay geri alindi: siparis hemen kapanir


async def test_rental_takes_no_order_and_page_orders_stay(client):  # noqa: F811
    from tests.test_order_address_db import _order, _page

    cl = client
    await _new_guest(cl)
    iid = await _clothes(cl)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET kind = 'create_listing', constraints = jsonb_set(constraints, '{matrix,action}', '\"kiraya vermek\"') WHERE id = %s", (iid,))
    assert (await _view(cl, iid))["order"] is None
    assert (await cl.post(f"/v1/jobs/{iid}/order", json=AYAR)).status_code == 409

    # isletme sayfasi satici bilgisi girmeden eskisi gibi siparis alir; evden calisanin adresi yalniz siparis adiminda
    biz, lid = await _page(cl)
    jid = _q("SELECT id FROM core.intents WHERE constraints ->> 'listing_id' = %s", lid)[0][0]
    _q("""UPDATE core.intents SET constraints = jsonb_set(constraints, '{booking,contact}', '{"address": "Gizli Sokak No 9", "show_address": false}')
           WHERE id = %s""", jid)
    await _new_guest(cl)
    raw = (await cl.get(f"/v1/listings/{lid}")).text
    assert "Gizli Sokak" not in raw and "terms" not in json.loads(raw)["listing"]["order"]
    assert "Gizli Sokak" in (await cl.get(f"/v1/listings/{lid}/seller")).text
    r = await _order(cl, lid, "pickup")
    assert r.status_code == 200, r.text
    o = await _mine(cl, r.json()["order_id"])
    assert "seller" not in o and "pay" not in o
    await _as(cl, biz)
    await _do(cl, o["id"], "accept")
    assert _q("SELECT payment FROM core.shop_orders WHERE id = %s", o["id"])[0][0] is None
