"""Islemin icinden yazisma (Anayasa 13.14 i; 115): siparisin ve randevunun iki tarafi ayni konusmayi acar; baskasi goremez,
odenmemis siparisin konusmasi yoktur, sikayet yalniz konusmayi kapatir, sure dolunca konusma silinir kayit kalir."""
import pytest

from tests.test_booking_db import SETUP, _as, _new_guest
from tests.test_flow_db import ADMIN, client as _client  # noqa: F401
from tests.test_order_address_db import _q
from tests.test_seller_orders_db import _buy, _do, _incoming, _mine, _shop, _start, client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")


async def _talk(cl, kind, ref, status=200) -> dict:
    r = await cl.get(f"/v1/talks/{kind}/{ref}")
    assert r.status_code == status, r.text
    return r.json()


async def _say(cl, kind, ref, text, status=200) -> dict:
    r = await cl.post(f"/v1/talks/{kind}/{ref}/messages", json={"text": text})
    assert r.status_code == status, r.text
    return r.json()


def _texts(v) -> list[str]:
    return [i["text"] for i in v["room"]["items"] if i["type"] == "msg"]


async def _alerts(cl) -> list[dict]:
    return [b for b in (await cl.get("/v1/me")).json()["screen"]["blocks"] if b["type"] == "alert" and "konusma=" in (b.get("href") or "")]


async def test_order_talk_between_two_accounts(client):  # noqa: F811
    cl = client
    biz, iid, lid, _ = await _shop(cl)
    cust = await _new_guest(cl)
    x = await _start(cl, lid)
    await _talk(cl, "order", x["order_id"], 404)                      # odenmemis siparis saticida yoktur, konusmasi da
    oid = await _buy(cl, lid, qty=1)
    assert (await _mine(cl, oid))["unread"] == 0
    v = await _talk(cl, "order", oid)
    assert v["room"]["side"] == "requester" and v["room"]["open"] and v["room"]["counterpart"] == "Deneme Giyim Ltd. Şti."
    assert v["room"]["about"].startswith("1 adet ") and v["room"]["about"].endswith("TL")
    assert any("ödendi" in i["text"] for i in v["room"]["items"]) and v["chips"]
    # numara yazmak yeniden sorulmaz: satici zaten gorur
    v = await _say(cl, "order", oid, "Kapıcıya bırakın, numaram 0532 111 22 33")
    assert _texts(v) == ["Kapıcıya bırakın, numaram 0532 111 22 33"]
    await _say(cl, "order", oid, " ", 422)

    await _as(cl, biz)
    assert (await _incoming(cl, iid, oid))["unread"] == 1
    a = await _alerts(cl)
    assert len(a) == 1 and "Kapıcıya" in a[0]["text"] and a[0]["href"].endswith(f"order-{oid}")
    v = await _talk(cl, "order", oid)
    assert v["room"]["side"] == "provider" and v["room"]["counterpart"] == "Ayşe Yılmaz" and len(_texts(v)) == 1
    assert (await _incoming(cl, iid, oid))["unread"] == 0 and not await _alerts(cl)
    await _say(cl, "order", oid, "Tamam. Kaporayı IBAN'ıma yatırır mısın?")
    await _do(cl, oid, "shipped", carrier="Yurtiçi Kargo", tracking="1234567890")

    await _as(cl, cust)
    assert (await _mine(cl, oid))["unread"] == 1 and (await _alerts(cl))[0]["text"].startswith("Deneme Giyim")
    v = await _talk(cl, "order", oid)
    msgs = [i for i in v["room"]["items"] if i["type"] == "msg"]
    assert msgs[0]["seen"] is True and "ayrıca ödeme" in msgs[1]["warn"]
    assert any("1234567890" in i["text"] for i in v["room"]["items"] if i["type"] == "record")
    assert not await _alerts(cl)

    # ucuncu kisi ne gorur ne yazar ne sikayet eder
    await _new_guest(cl)
    await _talk(cl, "order", oid, 404)
    await _say(cl, "order", oid, "merhaba", 404)
    assert (await cl.post(f"/v1/talks/order/{oid}/report", json={"reason": "fraud"})).status_code == 404
    assert (await cl.get(f"/v1/talks/x/{oid}")).status_code == 422


async def test_report_closes_only_the_talk(client):  # noqa: F811
    cl = client
    biz, iid, lid, _ = await _shop(cl)
    cust = await _new_guest(cl)
    oid = await _buy(cl, lid)
    assert (await cl.post(f"/v1/talks/order/{oid}/report", json={"reason": "fraud"})).status_code == 422      # mesaj yok
    await _as(cl, biz)
    await _say(cl, "order", oid, "Parayı bir de elden ver.")
    await _as(cl, cust)
    r = await cl.post(f"/v1/talks/order/{oid}/report", json={"reason": "fraud", "note": "İkinci kez para istiyor"})
    assert r.status_code == 200, r.text
    ev = _q("SELECT evidence FROM core.reports WHERE id = %s", r.json()["id"])[0][0]
    assert [m["text"] for m in ev["messages"]] == ["Parayı bir de elden ver."]
    _q("UPDATE core.reports SET status = 'actioned' WHERE id = %s", r.json()["id"])
    v = await _talk(cl, "order", oid)
    assert v["room"]["open"] is False and v["room"]["blocked"] == "admin" and v["chips"] == []
    await _say(cl, "order", oid, "alo", 409)
    assert (await _do(cl, oid, "cancel"))["status"] == "cancelled"                                          # siparisin adimlari surer


async def test_booking_talk_and_retention(client):  # noqa: F811
    from app.privacy import retention

    cl = client
    biz = await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    lid = (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})).json()["listing_id"]
    cust = await _new_guest(cl)
    days = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).json()
    day = next(d["date"] for d in days["days"] if d.get("free", True) and d["date"] > days["days"][0]["date"])
    slots = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()["slots"]
    t = next(s["time"] for s in slots if s["free"])
    r = await cl.post(f"/v1/listings/{lid}/book", json={"services": ["Saç kesimi"], "day": day, "time": t, "name": "Ayşe", "phone": "0532 111 22 33", "consent": True})
    assert r.status_code == 200, r.text
    bid = r.json()["booking_id"]
    await _say(cl, "booking", bid, "Yeri tarif eder misin?")
    await _as(cl, biz)
    b = next(x for x in (await cl.get(f"/v1/jobs/{jid}/booking")).json()["requests"] if x["id"] == bid)
    assert b["unread"] == 1
    v = await _say(cl, "booking", bid, "Meydandaki eczanenin yanı.")
    assert v["room"]["about"].startswith("Saç kesimi · ")
    assert len(_texts(v)) == 2 and any(i["text"].startswith("Randevu istendi") for i in v["room"]["items"])
    await _as(cl, cust)
    assert next(x for x in (await cl.get("/v1/bookings")).json()["bookings"] if x["id"] == bid)["unread"] == 1

    # sonuclanali 30 gun gecince yazilamaz ama okunur; saklama suresi dolunca konusma silinir, randevu kaydi kalir
    _q("UPDATE core.bookings SET starts_at = now() - interval '41 days', ends_at = now() - interval '41 days' + interval '30 minutes' WHERE id = %s", bid)
    assert (await _talk(cl, "booking", bid))["room"]["open"] is False
    await _say(cl, "booking", bid, "alo", 409)
    _q("UPDATE core.bookings SET starts_at = now() - interval '1200 days', ends_at = now() - interval '1200 days' + interval '30 minutes' WHERE id = %s", bid)
    assert (await retention.run())["work_talks"] >= 2
    assert not _q("SELECT 1 FROM core.events WHERE payload ->> 'room' = %s", bid) and _q("SELECT 1 FROM core.bookings WHERE id = %s", bid)
