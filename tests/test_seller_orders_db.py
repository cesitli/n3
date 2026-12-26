"""Urun ilanindan kartla satin alma uctan uca (Anayasa 7.21, 13.16 d; 114): dogrulanmamis satici satamaz, alici once saticiyi
ve toplami gorur, siparis yalniz odeme gecince kesinlesir, iptal ve iadede para karta doner, adet ilan degisince korunur."""
import json

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.legal import company
from tests.test_booking_db import _as, _new_guest
from tests.test_edit_db import _cons, _node
from tests.test_flow_db import ADMIN, PW, client as _client  # noqa: F401
from tests.test_listing_face_db import _clothes, _p
from tests.test_listing_text_db import _view
from tests.test_org_badges_db import _admin
from tests.test_order_address_db import ADRES, _q

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")

SECRET = "f" * 48
SATICI = {"title": "Deneme Giyim Ltd. Şti.", "tax_office": "19 Mayıs", "tax_no": company()["vergi_no"], "phone": "0362 111 22 33",
          "address": "Deneme Mahallesi Örnek Sokak No 5", "city": "Samsun", "district": "Atakum", "consent": True}
AYAR = {"on": True, "stock": 3, "ship_days": 2, "delivery": [{"kind": "pickup"}, {"kind": "cargo", "fee_try": 90}]}


async def _seller(cl, status: int = 200, **more) -> dict:
    r = await cl.post("/v1/me/seller", json={**SATICI, **more})
    assert r.status_code == status, r.text
    return r.json()


@pytest.fixture
async def client(monkeypatch, _client):  # noqa: F811
    """Deneme odeme kurulusu acik (para cekilmez); bildirim ve iade gercek yoldan, n3_payments rolundeki baglantiyla."""
    from app.config import get_settings
    from app.db import pool

    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='n3_pay') THEN
                       CREATE ROLE n3_pay LOGIN IN ROLE n3_payments; END IF; END $$""")
        c.execute(psycopg.sql.SQL("ALTER ROLE n3_pay PASSWORD {}").format(psycopg.sql.Literal(PW)))
    p = conninfo_to_dict(ADMIN)
    host = p.get("host") or "127.0.0.1"
    monkeypatch.setenv("N3_PAYMENTS_DATABASE_URL", make_conninfo(host="127.0.0.1" if host.startswith("/") else host, port=p.get("port") or "5432",
                                                                 dbname=p["dbname"], user="n3_pay", password=PW))
    monkeypatch.setenv("N3_PSP", "fake")
    monkeypatch.setenv("N3_PSP_FAKE_SECRET", SECRET)
    get_settings.cache_clear()
    yield _client
    if pool._pay_pool is not None:
        await pool._pay_pool.close()
        pool._pay_pool = None
    get_settings.cache_clear()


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


async def _start(cl, lid, status=200, **more) -> dict:
    body = {"qty": 1, "delivery": "cargo", "name": "Ayşe Yılmaz", "phone": "0532 111 22 33", "email": "alici@ornek.com", "consent": True,
            "address": ADRES, "choice": {"beden": "M"}, "total_try": 540, **more}
    r = await cl.post(f"/v1/listings/{lid}/buy", json={k: v for k, v in body.items() if v is not None})
    assert r.status_code == status, r.text
    return r.json()


async def _pay(cl, ref, ok=True, kurus=54000) -> str:
    """Kurulusun imzali bildirimi (oturumdan bagimsiz)."""
    from app.payments.fake import FakeAdapter

    r = await cl.post("/v1/payments/callback/fake", data=FakeAdapter(SECRET, "https://test").signed_form(ref, "success" if ok else "failed", kurus))
    assert r.status_code == 200 and r.text == "OK", r.text
    return _q("SELECT status FROM core.deal_payments WHERE merchant_oid = %s", ref)[0][0]


async def _buy(cl, lid, kurus=54000, **more) -> str:
    x = await _start(cl, lid, **more)
    assert await _pay(cl, x["ref"], kurus=kurus) == "paid"
    return x["order_id"]


async def _do(cl, oid, action, status=200, **more):
    r = await cl.post(f"/v1/orders/{oid}", json={"action": action, **more})
    assert r.status_code == status, r.text
    return r.json()


async def _all(cl) -> list[dict]:
    return (await cl.get("/v1/bookings")).json()["orders"]


async def _mine(cl, oid) -> dict:
    return next(o for o in await _all(cl) if o["id"] == oid)


async def _incoming(cl, iid, oid) -> dict:
    return next(o for o in (await _view(cl, iid))["order"]["orders"] if o["id"] == oid)


def _state(oid) -> tuple:
    return _q("""SELECT o.status, p.status FROM core.shop_orders o JOIN core.deal_payments p ON p.ref_id = o.id
                  WHERE o.id = %s ORDER BY p.created_at DESC LIMIT 1""", oid)[0]


def _stock(lid) -> int:
    return _node(lid)["order"]["items"][0]["stock"]


async def test_unverified_seller_cannot_sell(client):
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
    assert "order" not in await _face(cl, lid) and (await cl.get(f"/v1/listings/{lid}/buy")).status_code == 409

    for bad in ({"tax_no": "1234567891"}, {"tax_no": "12345678901"}, {"address": "ev"}, {"title": "Bak www.ornek.com"}, {"phone": "123"}):
        await _seller(cl, 422, **bad)
    assert (await _seller(cl))["state"] == "pending"
    assert "order" not in await _face(cl, lid) and (await _view(cl, iid))["order"]["closed"]   # onay bekliyor: hala kapali
    owner = str(_q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0])

    await _new_guest(cl)
    await _start(cl, lid, 409)
    r = await cl.post(f"/v1/admin/sellers/{owner}", json={"action": "accept", "reason": "Vergi kaydı eşleşti"})
    assert r.status_code in (403, 404)
    jid = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    _admin(str(_q("SELECT owner_id FROM core.intents WHERE id = %s", jid)[0][0]))
    row = next(x for x in (await cl.get("/v1/admin")).json()["sellers"] if x["id"] == owner)
    assert row["status"] == "pending" and SATICI["title"] in json.dumps(row, ensure_ascii=False)
    r = await cl.post(f"/v1/admin/sellers/{owner}", json={"action": "accept", "reason": "Vergi kaydı eşleşti"})
    assert r.status_code == 200, r.text
    face = await _face(cl, lid)
    assert face["order"]["seller"] == {"title": SATICI["title"], "verified": True}
    assert _q("SELECT count(*) FROM core.admin_log WHERE action = 'seller.accept' AND target_id = %s", owner)[0][0] == 1

    # unvan degisikligi yeniden onay ister, o arada eskisi gecerli; eskisine donerse onay gerekmez
    await _as(cl, biz)
    assert (await _view(cl, iid))["order"]["closed"] is None
    out = await _seller(cl, title="Yeni Giyim Ltd. Şti.")
    assert out["state"] == "pending" and out["open"] and out["live_title"] == SATICI["title"]
    face = await _face(cl, lid)
    assert face["order"]["seller"]["title"] == SATICI["title"] and any("14 gün" in t["v"] for t in face["order"]["terms"])
    assert (await _seller(cl))["state"] == "active"

    # para sitenin POS'una gelir: baska sirketin payini dagitacak hizmet acilana kadar o satici satamaz ve nedenini gorur
    _q("UPDATE core.sellers SET live = live || '{\"tax_no\": \"1234567890\"}' WHERE owner_id = %s", owner)
    assert "order" not in await _face(cl, lid) and "pazaryeri" in (await _view(cl, iid))["order"]["closed"]


async def test_card_closed_means_no_sale(client, monkeypatch):
    from app.config import get_settings

    cl = client
    _, iid, lid, _ = await _shop(cl)
    assert "order" in await _face(cl, lid)
    monkeypatch.setenv("N3_PSP", "off")
    get_settings.cache_clear()
    assert "order" not in await _face(cl, lid) and "Kartla ödeme" in (await _view(cl, iid))["order"]["closed"]
    await _new_guest(cl)
    await _start(cl, lid, 409)


async def test_payment_makes_the_order_final(client):
    cl = client
    biz, iid, lid, owner = await _shop(cl)
    cust = await _new_guest(cl)
    raw = (await cl.get(f"/v1/listings/{lid}")).text
    face = json.loads(raw)["listing"]
    assert SATICI["address"] not in raw and "0362" not in raw                                   # herkese acik kayitta yok
    head = {b["type"]: b for b in [*face["screen"]["head"], *face["screen"]["blocks"]]}
    assert head["product"]["opens"] == "order" and head["product"]["button"] == "Satın al" and "message" in head
    v = await cl.get(f"/v1/listings/{lid}/buy")
    assert SATICI["address"] in v.text and v.headers["cache-control"] == "no-store"
    assert {"Kargo", "İade", "İade kargosu"} <= {t["k"] for t in v.json()["order"]["terms"]}

    # secenek eksik, toplam eski, adres yok, onay yok: ne siparis ne odeme olusur
    await _start(cl, lid, 422, choice={})
    await _start(cl, lid, 422, choice={"beden": "XXL"})
    await _start(cl, lid, 409, total_try=450)
    await _start(cl, lid, 422, address=None)
    await _start(cl, lid, 422, consent=False)
    r = await cl.post(f"/v1/listings/{lid}/order", json={"items": [{"name": face["order"]["items"][0]["name"], "qty": 1}], "delivery": "pickup",
                                                         "name": "Ayşe", "phone": "0532 111 22 33", "consent": True})
    assert r.status_code == 409                                                                 # odemesiz siparis yolu kapali
    assert not _q("SELECT 1 FROM core.shop_orders WHERE listing_id = %s", lid) and not _q("SELECT 1 FROM core.deal_payments WHERE payee_id = %s", owner)

    # odenmemis siparis kimsenin listesinde yok, adedi kisa sure tutar; yeniden deneyince eskisi birakilir
    x = await _start(cl, lid)
    assert x["checkout"] == {"kind": "embed", "url": f"https://test/odeme/deneme/{x['ref']}"} and x["amount"] == "540 TL"
    assert (await cl.get(f"/v1/deals/{x['ref']}")).json()["status"] == "created"
    assert await _all(cl) == [] and (await _face(cl, lid))["order"]["items"][0]["available"] == 2
    assert await _pay(cl, x["ref"], ok=False) == "failed"
    y = await _start(cl, lid)
    assert _state(x["order_id"]) == ("cancelled", "failed") and (await _face(cl, lid))["order"]["items"][0]["available"] == 2
    assert not _q("SELECT 1 FROM core.events WHERE owner_id = %s AND payload ->> 'order_id' = %s", owner, y["order_id"])
    await _as(cl, biz)
    assert (await _view(cl, iid))["order"]["orders"] == []
    await _do(cl, y["order_id"], "accept", 409)                                                 # satici odenmemisi kesinlestiremez
    assert (await cl.get(f"/v1/deals/{y['ref']}")).status_code == 404                           # odemeyi yalniz odeyen gorur

    # odeme gecince kendiliginden kesinlesir; bildirim tekrar gelirse bir sey degismez
    assert await _pay(cl, y["ref"]) == "paid" and await _pay(cl, y["ref"]) == "paid" and await _pay(cl, y["ref"], ok=False) == "paid"
    oid = y["order_id"]
    assert _state(oid) == ("accepted", "paid") and _stock(lid) == 2
    assert _q("SELECT count(*) FROM core.events WHERE owner_id = %s AND kind = 'order_paid'", owner)[0][0] == 1
    row = await _incoming(cl, iid, oid)
    assert row["status"] == "accepted" and row["can_ship"] and row["contact"]["name"] == "Ayşe Yılmaz" and row["address"] == "open"
    scr = json.dumps((await cl.get("/v1/me")).json(), ensure_ascii=False)
    assert f"/is/{iid}" in scr and "yeni sipariş" in scr                                        # panelde ilanin isine baglanti

    await _as(cl, cust)
    o = await _mine(cl, oid)
    assert o["choice"] == "Beden: M" and o["total_try"] == 540 and o["money"] == "paid" and o["seller"]["title"] == SATICI["title"]
    me = (await cl.get("/v1/me/buyer")).json()
    assert me == {"verified": False, "name": "Ayşe Yılmaz", "phone": "05321112233"}             # bir daha sorulmaz
    assert not _q("SELECT 1 FROM core.payments WHERE merchant_oid = %s", y["ref"])              # kredi degildir


async def test_cancel_and_late_payment_go_back_to_the_card(client):
    from app import deals
    from app.credit import worker

    cl = client
    biz, iid, lid, _ = await _shop(cl, stock=1)
    cust = await _new_guest(cl)
    oid = await _buy(cl, lid)
    assert _stock(lid) == 0
    await _start(cl, lid, 409)                                                                  # tukendi
    await _do(cl, oid, "cancel")
    assert _state(oid) == ("cancelled", "refunding") and _stock(lid) == 1
    assert (await _mine(cl, oid))["money"] == "refunding"
    out = await worker.run_once()
    assert out["deal_refunds"]["done"] >= 1 and _state(oid) == ("cancelled", "refunded")
    assert (await deals.refunds("t"))["done"] == 0                                              # ikinci kez iade edilmez
    assert (await _mine(cl, oid))["money_label"] == "Para kartına döndü"

    # vazgecilen odemenin parasi sonradan gelirse siparis canlanmaz, para doner
    x = await _start(cl, lid)
    oid = await _buy(cl, lid)
    assert await _pay(cl, x["ref"]) == "refunding" and _state(x["order_id"]) == ("cancelled", "refunding")
    assert _state(oid) == ("accepted", "paid")
    # satici da iptal edebilir; alicinin parasi yine doner
    await _as(cl, biz)
    await _do(cl, oid, "cancel")
    assert _state(oid) == ("cancelled", "refunding")
    # tutar uyusmazsa siparis kesinlesmez, finans bakar
    await _as(cl, cust)
    z = await _start(cl, lid)
    assert await _pay(cl, z["ref"], kurus=100) == "review" and _state(z["order_id"])[0] == "pending"
    assert any(r["ref"] == z["ref"] for r in await worker.audit())
    # finans bakti: ortak test veritabaninda acik sorun birakma (sonraki denetim denemeleri temiz baslar)
    _q("UPDATE core.deal_payments SET status = 'failed' WHERE merchant_oid = %s", z["ref"])
    assert not any(r["ref"] == z["ref"] for r in await worker.audit())


async def test_unpaid_order_expires(client):
    from app.credit import worker

    cl = client
    _, _, lid, _ = await _shop(cl)
    await _new_guest(cl)
    x = await _start(cl, lid)
    _q("UPDATE core.deal_payments SET expires_at = now() - interval '1 hour' WHERE merchant_oid = %s", x["ref"])
    _q("UPDATE core.shop_orders SET hold_until = now() - interval '1 hour' WHERE id = %s", x["order_id"])
    await worker.timers()
    assert _state(x["order_id"]) == ("cancelled", "expired") and not _q("SELECT 1 FROM core.order_addresses WHERE order_id = %s", x["order_id"])


async def test_shipping_receipt_and_return(client):
    cl = client
    biz, iid, lid, _ = await _shop(cl)
    cust = await _new_guest(cl)
    oid = await _buy(cl, lid)
    assert not (await _mine(cl, oid))["result"]["can_answer"]                                  # kargoya verilmeden "teslim aldin mi" sorulmaz
    await _as(cl, biz)
    await _do(cl, oid, "shipped", 422, carrier="Yurtiçi Kargo", tracking="")
    await _do(cl, oid, "shipped", carrier="Yurtiçi Kargo", tracking="123 4567")
    assert (await _incoming(cl, iid, oid))["can_ship"]                                         # yanlis numara duzeltilebilir
    await _as(cl, cust)
    o = await _mine(cl, oid)
    assert o["shipment"]["carrier"] == "Yurtiçi Kargo" and o["shipment"]["no"] == "1234567" and not o["can_cancel"]
    await _do(cl, oid, "cancel", 409)                                                          # kargodaki siparis iptal edilmez, iade edilir
    await _do(cl, oid, "shipped", 404, carrier="Yurtiçi Kargo", tracking="999999")
    # "Teslim aldim": iki tarafin tek sonucu; siparis de o an biter, cayma suresi baslar
    r = await cl.post(f"/v1/results/{o['result']['result_id']}/attest", json={"answer": "done"})
    assert r.status_code == 200, r.text
    assert _state(oid) == ("fulfilled", "paid") and _q("SELECT state FROM core.results WHERE ref_id = %s", oid)[0][0] == "confirmed"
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
    assert row["return"]["kind"] == "fault" and row["return"]["note"] == "Dikişi sökük" and row["can_finish_return"]
    assert not _q("SELECT 1 FROM core.shop_orders WHERE return_req::text LIKE '%%999%%'")
    await _do(cl, oid, "return_reject", 422)                                                   # gerekcesiz red olmaz
    await _do(cl, oid, "return_reject", note="Ürün giyilmiş ve yıkanmış")
    await _do(cl, oid, "return_reject", 409, note="Bir daha yazıyorum")
    await _as(cl, cust)
    o = await _mine(cl, oid)
    assert o["return"]["rejected"] and "giyilmiş" in o["return"]["why"] and "can_drop_return" not in o
    await _do(cl, oid, "return_reject", 404, note="Ben satıcı değilim")
    await _do(cl, oid, "return_done", 404)
    await _as(cl, biz)
    await _do(cl, oid, "return_done")                                                          # fikrini degistirip iadeyi tamamlar
    assert _state(oid) == ("returned", "refunding")                                            # para kendiliginden doner
    await _do(cl, oid, "return_done", 409)
    assert _q("SELECT voided_at IS NOT NULL FROM core.cash_outcomes WHERE source = 'order' AND ref_id = %s", oid)[0][0]
    await _new_guest(cl)
    await _do(cl, oid, "return", 404)


async def test_guest_order_follows_the_account(client):
    """Misafirken alinan urun, hesabina gecince siparisi ve odemesiyle birlikte gider."""
    cl = client
    _, _, lid, _ = await _shop(cl)
    await _new_guest(cl)
    oid = await _buy(cl, lid)
    guest = _q("SELECT customer_id FROM core.shop_orders WHERE id = %s", oid)[0][0]
    await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    acc = _q("SELECT owner_id FROM core.intents WHERE id = %s", jid)[0][0]
    _q("SELECT core.merge_guest(%s, %s)", guest, acc)
    assert (await _mine(cl, oid))["money"] == "paid"


async def test_bought_from_a_sentence(client):
    """Sohbet: "Siyah M beden tişört istiyorum" -> uyan ilan, satin alma isareti ve cumledeki secenek hazir."""
    cl = client
    biz, _, lid, _ = await _shop(cl)
    await _new_guest(cl)
    for text in ("M beden kadın tişört istiyorum", "500 liraya kadar M beden tişört almak istiyorum"):
        r = (await cl.post("/v1/chat", json={"message": text})).json()
        res = next(b for b in r["screen"]["blocks"] if b["type"] == "results")
        x = next(i for i in [*res["items"], *res["near"]] if i["listing_id"] == lid)
        assert x["buy"] is True and x["picks"] == {"beden": "M"}, x
    await _as(cl, biz)
    r = (await cl.post("/v1/search", json={"q": "M beden kadın tişört", "drop": []})).json()
    res = next(b for b in r["screen"]["blocks"] if b["type"] == "results")
    assert not next(i for i in [*res["items"], *res["near"]] if i["listing_id"] == lid).get("buy")   # kendi ilani


async def test_stock_survives_edits_and_republish(client):
    cl = client
    biz, iid, lid, owner = await _shop(cl, delivery=[{"kind": "pickup"}], exempt="custom")
    face = await _face(cl, lid)
    assert any("cayma hakkı yok" in t["v"] for t in face["order"]["terms"])
    await _new_guest(cl)
    oid = await _buy(cl, lid, delivery="pickup", address=None, total_try=450, kurus=45000)
    await _as(cl, biz)
    assert (await _incoming(cl, iid, oid))["status"] == "accepted"
    await _p(cl, iid, price=400)
    assert _node(lid)["order"]["items"][0] == {"name": "Kadın tişört", "price_try": 400, "unit": "adet", "stock": 2}
    assert (await _view(cl, iid))["order"]["setup"]["stock"] == 2
    for on in (False, True):
        assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": on})).status_code == 200
    lid2 = _cons(iid)["listing_id"]
    assert lid2 != lid and _stock(lid2) == 2
    assert (await _incoming(cl, iid, oid))["status"] == "accepted"                             # eski ilanin siparisi isin altinda durur
    await cl.post(f"/v1/jobs/{iid}/order", json={**AYAR, "stock": 9})
    assert _stock(lid2) == 9
    await cl.post(f"/v1/jobs/{iid}/order", json={"on": False})
    assert "order" not in _node(lid2)
    await cl.post(f"/v1/jobs/{iid}/order", json=AYAR)
    _q("UPDATE core.sellers SET draft = live, live = NULL, status = 'revoked' WHERE owner_id = %s", owner)
    assert "order" not in await _face(cl, lid2)                                                # onay geri alindi: satis hemen kapanir


async def test_rental_is_not_sold_and_page_orders_stay(client):
    from tests.test_order_address_db import _order, _page

    cl = client
    await _new_guest(cl)
    iid = await _clothes(cl)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET kind = 'create_listing', constraints = jsonb_set(constraints, '{matrix,action}', '\"kiraya vermek\"') WHERE id = %s", (iid,))
    assert (await _view(cl, iid))["order"] is None
    assert (await cl.post(f"/v1/jobs/{iid}/order", json=AYAR)).status_code == 409

    # isletme sayfasi eskisi gibi siparis istegi alir: odeme, satici bilgisi ve kosul yok, isletme onaylar
    biz, lid = await _page(cl)
    await _new_guest(cl)
    assert "terms" not in (await _face(cl, lid))["order"] and (await cl.get(f"/v1/listings/{lid}/buy")).status_code == 409
    r = await _order(cl, lid, "pickup")
    assert r.status_code == 200, r.text
    o = await _mine(cl, r.json()["order_id"])
    assert o["status"] == "pending" and o["can_cancel"] and not {"seller", "money"} & set(o)
    await _as(cl, biz)
    await _do(cl, o["id"], "accept")
    assert _q("SELECT status FROM core.shop_orders WHERE id = %s", o["id"])[0][0] == "accepted"
