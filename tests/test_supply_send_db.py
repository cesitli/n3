"""Siparisi tedarikciye iletme (Anayasa 13.19 m; 121): tutar onaydan once gorunur, onaysiz para dusmez, cevap kaybolsa da
ikinci siparis acilmaz, kargoya verilince alici haberi alir. Hizmetler taklittir (tests/sahte_hizmet.py)."""
import asyncio

import pytest

from app.supply import gates, send
from tests.sahte_hizmet import BAYI, KARGO, Hizmet
from tests.test_booking_db import _as, _new_guest
from tests.test_order_address_db import _q
from tests.test_seller_orders_db import _buy, _do, client  # noqa: F401
from tests.test_flow_db import ADMIN, client as _client  # noqa: F401
from tests.test_supply_db import _bekle, _ilanlar, _katalog, ted  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")


@pytest.fixture
def hizmet(monkeypatch):
    h = Hizmet()
    _q("WITH x AS (UPDATE core.supply_sends SET due_at = NULL RETURNING 1) SELECT count(*) FROM x")      # onceki denemelerin siparisleri bu hizmete sorulmaz
    monkeypatch.setattr(gates, "_transport", h.transport())
    return h


async def _bagla(cl, iid, status=200, **more) -> dict:
    r = await cl.post(f"/v1/jobs/{iid}/supply/send", json={"service": "akillibayi", "key": BAYI, "cargo": "basitkargo", "cargo_key": KARGO, "desi": 2, "sender": "adr-1", **more})
    assert r.status_code == status, r.text
    await _dur()
    return r.json()


async def _dur() -> None:
    while send._running:
        await asyncio.gather(*send._running)


async def _bak(cl, iid, oid, isle=True) -> dict:
    """Siradaki adimi hemen isletir ve saticinin gordugunu doner."""
    if isle:
        _q("UPDATE core.supply_sends SET due_at = now() WHERE order_id = %s AND due_at IS NOT NULL RETURNING 1", oid)
        await send.run(200)
    return next(o for o in (await _bekle(cl, iid))["orders"] if o["id"] == oid)["supply"]


async def _ilet(cl, oid, total, status=200) -> None:
    r = await cl.post(f"/v1/orders/{oid}/supplier/send", json={"total": total})
    assert r.status_code == status, r.text
    await _dur()


async def _siparis(cl, ted, **more) -> tuple[str, str, str, str]:  # noqa: F811
    """Yayindaki katalog, bagli hesap ve odenmis iki adetlik siparis: (satici, is, alici, siparis)."""
    biz, iid, _ = await _katalog(cl, ted)
    await _bagla(cl, iid, **more)
    cust = await _new_guest(cl)
    oid = await _buy(cl, _ilanlar(iid)["K0"]["id"], 37000, qty=2, choice=None, total_try=370)
    await _as(cl, biz)
    return biz, iid, cust, oid


async def test_order_is_sent_after_approval_and_tracked(client, ted, hizmet):  # noqa: F811
    cl = client
    biz, iid, cust, oid = await _siparis(cl, ted)
    s = (await _bak(cl, iid, oid))["send"]
    assert (s["state"], s["buy"], s["pack"], s["cargo"], s["total"], s["left"], s["company"]) == ("ask", 202.0, 5.0, 88.0, 295.0, 75.0, "Sürat Kargo")
    assert "1 yeni sipariş" in str((await cl.get("/v1/me")).json())  #  panelde saticiyi bekliyor
    assert not hizmet.orders and not hizmet.labels and hizmet.balance == 10_000                       # onaydan once hicbir sey gecilmedi
    await _ilet(cl, oid, 290.0, 409)                                                                # gormedigi tutar onaylanmaz
    await _ilet(cl, oid, 295.0)
    x = await _bak(cl, iid, oid, isle=False)
    assert x["send"]["state"] == "sent" and x["sent_at"] and x["send"]["no"] == "61020001" and len(hizmet.orders) == len(hizmet.labels) == 1
    g, e = hizmet.orders["61020001"], next(iter(hizmet.labels.values()))["istek"]
    assert g["items"] == [{"sku": "K0", "qty": 2}] and g["endCustomerName"] == "Ayşe Yılmaz" and "address" not in str(g) and "phone" not in str(g)
    assert e["client"]["phone"].startswith("5") and len(e["client"]["phone"]) == 10 and e["client"]["address"] and e["addressId"] == "adr-1" and e["content"]["packages"][0]["weight"] == 4
    assert "yeni sipariş" not in str((await cl.get("/v1/me")).json())  #  iletildi: saticiya is kalmadi
    await _ilet(cl, oid, 295.0, 409)                                                                # ikinci onay yok
    assert (await _bak(cl, iid, oid))["send"]["state"] == "sent"                                     # tedarikci hazirliyor
    g["status"] = "shipped"
    next(iter(hizmet.labels.values()))["shipmentInfo"]["handlerShipmentCode"] = "7300011122233"
    assert (await _bak(cl, iid, oid))["send"]["state"] == "shipped"
    await _as(cl, cust)
    o = next(o for o in (await cl.get("/v1/bookings")).json()["orders"] if o["id"] == oid)
    assert o["shipment"]["carrier"] == "Sürat Kargo" and o["shipment"]["no"] == "7300011122233" and "supply" not in o and "61020001" not in str(o)
    await _as(cl, biz)
    next(iter(hizmet.labels.values()))["status"] = "DELIVERED"
    assert (await _bak(cl, iid, oid))["send"]["state"] == "done"
    assert _q("SELECT status FROM core.shop_orders WHERE id = %s", oid)[0][0] == "fulfilled"
    # anahtarlar yalniz sifreli yerde
    for t in ("supply_accounts", "supply_sends", "events", "supply_feeds"):
        assert not _q(f"SELECT count(*) FROM core.{t} x WHERE x::text LIKE %s OR x::text LIKE %s", f"%{BAYI}%", f"%{KARGO}%")[0][0]


async def test_lost_answers_never_open_a_second_order(client, ted, hizmet):  # noqa: F811
    cl = client
    _, iid, _, oid = await _siparis(cl, ted)
    await _bak(cl, iid, oid)
    hizmet.lost = {"/api/v2/order/barcode", "/api/v1/dealer/orders"}                                 # ikisi de yapildi, cevabi gelmedi
    await _ilet(cl, oid, 295.0)
    s = (await _bak(cl, iid, oid, isle=False))["send"]
    assert s["state"] == "label" and "yeniden denenecek" in s["error"]
    assert (await _bak(cl, iid, oid))["send"]["state"] == "order"
    assert (await _bak(cl, iid, oid))["send"]["state"] == "sent"
    assert len(hizmet.orders) == 1 and len(hizmet.labels) == 1 and hizmet.posts("/dealer/orders") == 2 and hizmet.balance == 10_000 - 207


async def test_problems_wait_for_the_seller(client, ted, hizmet):  # noqa: F811
    cl = client
    hizmet.stock = 1
    _, iid, _, oid = await _siparis(cl, ted)
    s = (await _bak(cl, iid, oid))["send"]
    assert s["state"] == "held" and "1 adet kaldı" in s["error"]
    hizmet.stock, hizmet.balance = 50, 100
    assert (await cl.post(f"/v1/orders/{oid}/supplier/retry", json={})).status_code == 200
    await _dur()
    await _ilet(cl, oid, 295.0)
    s = (await _bak(cl, iid, oid, isle=False))["send"]
    assert s["state"] == "held" and "bakiyen" in s["error"] and s["barcode"] and not hizmet.orders
    hizmet.balance, hizmet.unit = 1000, 150.0                                                       # bakiye geldi, fiyat artti: yeniden sorulur
    assert (await cl.post(f"/v1/orders/{oid}/supplier/retry", json={})).status_code == 200
    await _dur()
    s = (await _bak(cl, iid, oid, isle=False))["send"]
    assert s["state"] == "ask" and s["total"] == 393.0 and s["left"] == -23.0
    await _ilet(cl, oid, 393.0)
    assert (await _bak(cl, iid, oid, isle=False))["send"]["state"] == "sent" and len(hizmet.labels) == 1      # alinmis barkod kullanilir


async def test_desi_is_corrected_per_product(client, ted, hizmet):  # noqa: F811
    """Tedarikcinin dosyasinda desi yok: satici sipariste duzeltir, urunun sonraki siparisi onu kullanir."""
    cl = client
    biz, iid, _, oid = await _siparis(cl, ted)
    s = (await _bak(cl, iid, oid))["send"]
    assert s["unit"] == 2 and hizmet.quoted == 4
    assert (await cl.post(f"/v1/orders/{oid}/supplier/retry", json={})).status_code == 409             # onay beklerken yalniz desi degisir
    assert (await cl.post(f"/v1/orders/{oid}/supplier/retry", json={"desi": 7})).status_code == 200
    await _dur()
    s = (await _bak(cl, iid, oid, isle=False))["send"]
    assert (s["state"], s["unit"], hizmet.quoted) == ("ask", 7, 14)
    await _new_guest(cl)
    iki = await _buy(cl, _ilanlar(iid)["K0"]["id"], 37000, qty=2, choice=None, total_try=370)
    await _as(cl, biz)
    assert (await _bak(cl, iid, iki))["send"]["unit"] == 7


async def test_price_rise_after_approval_asks_again(client, ted, hizmet):  # noqa: F811
    cl = client
    _, iid, _, oid = await _siparis(cl, ted)
    await _bak(cl, iid, oid)
    hizmet.unit = 120.0
    await _ilet(cl, oid, 295.0)
    s = (await _bak(cl, iid, oid, isle=False))["send"]
    assert s["state"] == "ask" and s["total"] == 333.0 and "arttı" in s["error"] and not hizmet.labels


async def test_cancelled_order_gives_the_cargo_money_back(client, ted, hizmet):  # noqa: F811
    cl = client
    biz, iid, cust, oid = await _siparis(cl, ted)
    await _bak(cl, iid, oid)
    await _ilet(cl, oid, 295.0)
    await _as(cl, cust)
    await _do(cl, oid, "cancel")
    await _as(cl, biz)
    s = (await _bak(cl, iid, oid))["send"]
    assert s["state"] == "stop" and "61020001" in s["error"] and "iptalini iste" in s["error"] and next(iter(hizmet.labels.values()))["status"] == "NEW"


async def test_supplier_cancels_then_a_new_order_is_possible(client, ted, hizmet):  # noqa: F811
    cl = client
    _, iid, _, oid = await _siparis(cl, ted)
    await _bak(cl, iid, oid)
    await _ilet(cl, oid, 295.0)
    hizmet.orders["61020001"]["status"] = "cancelled"
    s = (await _bak(cl, iid, oid))["send"]
    assert s["state"] == "held" and "iptal etti" in s["error"]
    assert (await cl.post(f"/v1/orders/{oid}/supplier/retry", json={})).status_code == 200
    await _dur()
    await _ilet(cl, oid, 295.0)
    s = (await _bak(cl, iid, oid, isle=False))["send"]
    assert s["state"] == "sent" and s["no"] == "61020002" and len(hizmet.labels) == 2


async def test_accounts_are_checked_and_private(client, ted, hizmet):  # noqa: F811
    cl = client
    biz, iid, v = await _katalog(cl, ted)
    assert v["send"]["on"] is False
    cust = await _new_guest(cl)
    oid = await _buy(cl, _ilanlar(iid)["K0"]["id"], 37000, qty=2, choice=None, total_try=370)          # baglanmadan once odenmis
    assert (await cl.post(f"/v1/jobs/{iid}/supply/send", json={"service": "akillibayi", "key": BAYI, "cargo": "basitkargo", "cargo_key": KARGO})).status_code == 404
    await _as(cl, biz)
    assert "geçersiz" in (await _bagla(cl, iid, 422, key="yanlis-anahtar-123"))["detail"]
    assert (await _bagla(cl, iid, 422, cargo_key=None))["detail"]
    v = await _bagla(cl, iid)
    assert v["send"]["on"] and v["send"]["sender"] == "adr-1" and len(v["send"]["senders"]) == 2 and BAYI not in str(v) and KARGO not in str(v)
    assert (await _bak(cl, iid, oid))["send"]["state"] == "ask"
    v = await _bagla(cl, iid, key=None, cargo_key=None, desi=5)                                     # anahtar yeniden istenmez
    assert v["send"]["desi"] == 5
    await _as(cl, cust)
    await _ilet(cl, oid, 295.0, 404)                                                                # alici onaylayamaz
    await _as(cl, biz)
    r = await cl.post(f"/v1/jobs/{iid}/supply/send/off")
    assert r.status_code == 200 and r.json()["send"]["on"] is False and not r.json()["send"]["has_cargo_key"]
    x = await _bak(cl, iid, oid)
    assert x["send"]["state"] == "stop" and x["can_send"]                                          # elle iletme duruyor
