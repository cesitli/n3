"""Sipariste teslimat adresi (Anayasa 8.7; 113) uctan uca: yalniz gereken teslim seklinde sorulur, sifreli durur,
isletme onaydan sonra gorur, her acisi kayda gecer, is bitince isletmeye kapanir; kayit kanuni sure (10 yil) durur."""
import json

import psycopg
import pytest

from app.config import get_settings
from app.privacy import seal
from tests.test_booking_db import _as, _new_guest
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)
from tests.test_promos_db import SETUP

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
SATIR = "Gülbahar Hatun Sokak No 7 Daire 3"
ADRES = {"line": SATIR, "city": "Samsun", "district": "Atakum"}


def _q(sql: str, *args):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


async def _page(cl) -> tuple[str, str]:
    biz = await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    setup = {**SETUP, "delivery": [{"kind": "pickup"}, {"kind": "cargo", "fee_try": 90}]}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return biz, r.json()["listing_id"]


async def _order(cl, lid, delivery="cargo", **more):
    return await cl.post(f"/v1/listings/{lid}/order", json={
        "items": [{"name": "Şampuan", "qty": 1}], "delivery": delivery, "name": "Ayşe Yılmaz", "phone": "0532 111 22 33",
        "consent": True, **more})


def _left(oid) -> int:
    return _q("SELECT count(*) FROM core.order_addresses WHERE order_id = %s", oid)[0][0]


async def _incoming(cl, oid) -> dict:
    from app.agent.orders import business_orders
    from app.db.pool import owner_tx

    owner = _q("SELECT owner_id FROM core.shop_orders WHERE id = %s", oid)[0][0]
    async with owner_tx(owner) as conn:
        return next(o for o in await business_orders(conn, owner, None) if o["id"] == oid)


async def test_address_is_asked_sealed_and_shown_after_accept(client):  # noqa: F811
    cl = client
    biz, lid = await _page(cl)
    cust = await _new_guest(cl)
    face = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    dl = {d["kind"]: d for d in face["order"]["delivery"]}
    assert dl["cargo"]["needs_address"] is True and "needs_address" not in dl["pickup"]

    # kargo adressiz, eksik ya da baglantili adresle olmaz; siparis de yazilmaz
    for bad in (None, {**ADRES, "line": "ev"}, {**ADRES, "line": SATIR + " https://ornek.com"}):
        r = await _order(cl, lid, **({"address": bad} if bad else {}))
        assert r.status_code == 422 and "dres" in r.json()["detail"], r.text
    assert not _q("SELECT 1 FROM core.shop_orders WHERE listing_id = %s", lid)

    r = await _order(cl, lid, address=ADRES)
    assert r.status_code == 200, r.text
    oid = r.json()["order_id"]
    # acik metin hicbir tabloda yok
    enc = bytes(_q("SELECT value_enc FROM core.order_addresses WHERE order_id = %s", oid)[0][0])
    assert "Gülbahar".encode() not in enc and json.loads(seal.unseal(enc, oid)) == ADRES
    with pytest.raises(seal.SealError):
        seal.unseal(enc, "baska-siparis")
    for table in ("core.shop_orders", "core.events", "core.jobs", "core.intents"):
        assert not _q(f"SELECT 1 FROM {table} t WHERE t::text LIKE %s", "%Gülbahar%"), table

    # alici kendi adresini gorur; isletme onaydan once yalniz il ve ilceyi
    assert (await cl.post(f"/v1/orders/{oid}/address")).json()["address"] == ADRES
    row = await _incoming(cl, oid)
    assert row["address"] == "after_accept" and (row["delivery"]["city"], row["delivery"]["district"]) == ("Samsun", "Atakum")
    await _as(cl, biz)
    r = await cl.post(f"/v1/orders/{oid}/address")
    assert r.status_code == 403 and "onayladıktan sonra" in r.json()["detail"]
    seen = "SELECT payload, actor_node_id FROM core.events WHERE kind = 'order_address_viewed' AND payload ->> 'order_id' = %s"
    assert not _q(seen, oid)

    assert (await cl.post(f"/v1/orders/{oid}", json={"action": "accept"})).status_code == 200
    r = await cl.post(f"/v1/orders/{oid}/address")
    assert r.json()["address"] == ADRES and r.headers["cache-control"] == "no-store"
    assert (await _incoming(cl, oid))["address"] == "open"
    log = _q(seen, oid)
    owner, customer = _q("SELECT owner_id, customer_id FROM core.shop_orders WHERE id = %s", oid)[0]
    assert len(log) == 1 and log[0][1] == owner
    assert _q("SELECT owner_id FROM core.events WHERE kind = 'order_address_viewed' AND payload ->> 'order_id' = %s", oid)[0][0] == customer

    # ucuncu kisi acamaz; uygulama rolu sifreli degeri dogrudan okuyamaz
    await _new_guest(cl)
    assert (await cl.post(f"/v1/orders/{oid}/address")).status_code == 404
    from app.db.pool import owner_tx
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        async with owner_tx(customer) as conn:
            await conn.execute("SELECT value_enc FROM core.order_addresses")

    # iki taraf da eski siparisin adresini gormeye devam eder; kayit 10 yil durur, sonra gece gorevi siler
    await _as(cl, biz)
    assert (await cl.post(f"/v1/orders/{oid}", json={"action": "fulfill"})).status_code == 200
    from app.privacy import retention
    await retention.run()
    assert _left(oid) == 1
    _q("UPDATE core.shop_orders SET decided_at = now() - interval '400 days' WHERE id = %s", oid)
    await retention.run()
    assert _left(oid) == 1 and (await cl.post(f"/v1/orders/{oid}/address")).json()["address"] == ADRES
    await _as(cl, cust)
    _q("UPDATE core.shop_orders SET created_at = now() - interval '3600 days' WHERE id = %s", oid)
    await retention.run()
    assert (await cl.post(f"/v1/orders/{oid}/address")).json()["address"] == ADRES
    _q("UPDATE core.shop_orders SET created_at = now() - interval '3660 days' WHERE id = %s", oid)
    assert (await retention.run())["addresses"] >= 1
    r = await cl.post(f"/v1/orders/{oid}/address")
    assert _left(oid) == 0 and r.status_code == 410 and "silindi" in r.json()["detail"]


async def test_pickup_needs_no_address_and_refused_order_forgets_it(client):  # noqa: F811
    cl = client
    biz, lid = await _page(cl)
    cust = await _new_guest(cl)
    r = await _order(cl, lid, "pickup", address=ADRES)      # gerekmeyen adres gonderilse de saklanmaz
    assert r.status_code == 200, r.text
    assert _left(r.json()["order_id"]) == 0
    declined = (await _order(cl, lid, address=ADRES)).json()["order_id"]
    await _as(cl, biz)
    assert (await cl.post(f"/v1/orders/{declined}", json={"action": "decline"})).status_code == 200
    assert _left(declined) == 0
    await _as(cl, cust)
    cancelled = (await _order(cl, lid, address=ADRES)).json()["order_id"]
    assert _left(cancelled) == 1
    assert (await cl.post(f"/v1/orders/{cancelled}", json={"action": "cancel"})).status_code == 200
    assert _left(cancelled) == 0
    # onaylandiktan sonra iptal: islem kaydi olustu, adres durur
    kept = (await _order(cl, lid, address=ADRES)).json()["order_id"]
    await _as(cl, biz)
    assert (await cl.post(f"/v1/orders/{kept}", json={"action": "accept"})).status_code == 200
    assert (await cl.post(f"/v1/orders/{kept}", json={"action": "cancel"})).status_code == 200
    assert _left(kept) == 1 and (await cl.post(f"/v1/orders/{kept}/address")).status_code == 200
    await _as(cl, cust)
    # cevapsiz kalan istek: suresi dolunca gider
    silent = (await _order(cl, lid, address=ADRES)).json()["order_id"]
    _q("UPDATE core.shop_orders SET hold_until = now() - interval '1 minute' WHERE id = %s", silent)
    _q("SELECT core.order_address_purge()")
    assert _left(silent) == 0


def test_new_key_still_opens_old_values(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "hmac_key", "h" * 40)
    monkeypatch.setattr(s, "seal_key", "")
    old = seal.seal("eski", "a")
    monkeypatch.setattr(s, "seal_key", "k" * 40)
    new = seal.seal("yeni", "a")
    assert (seal.unseal(old, "a"), seal.unseal(new, "a")) == ("eski", "yeni") and old[0] != new[0]
    monkeypatch.setattr(s, "seal_key", "kisa")
    assert not seal.ready()
    with pytest.raises(seal.SealError):
        seal.seal("x", "a")
