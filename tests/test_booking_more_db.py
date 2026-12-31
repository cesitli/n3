"""Randevunun eklenenleri (105): grup hizmeti ve kisi sayisi, ek hizmet, ozel gun, hizmete ozel saat, randevu arasi, saate gore
fiyat, duzenli randevu, bekleme listesi, kapora. Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
from datetime import date, datetime, timedelta

import pytest

from app.agent.booking import TZ
from tests.test_booking_db import _as, _new_guest
from tests.test_booking_tools_db import SETUP, _body, _cal, _free, _page
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
IBAN = "TR330006100519786457841326"      # saglamasi dogru ornek numara
ACC = {"iban": "TR33 0006 1005 1978 6457 8413 26", "holder": "Örnek Kuaför Ltd."}


def _svc(name, **k):
    return [{**s, **(k if s["name"] == name else {})} for s in SETUP["services"]]


async def _save(cl, jid, **extra):
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, **extra}, "publish": True})
    assert r.status_code == 200, r.text
    return r.json()


async def _slots(cl, lid, day, svc="Saç kesimi", **q):
    r = await cl.get(f"/v1/listings/{lid}/slots", params={"services": svc, "day": day, **q})
    assert r.status_code == 200, r.text
    return {x["time"]: x for x in r.json()["slots"]}


async def _mine(cl):
    return {b["id"]: b for b in (await cl.get("/v1/bookings")).json()["bookings"]}


async def test_group_service_shares_the_same_hour(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl, services=_svc("Fön", seats=5, price_try=200))
    pub = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["booking"]
    assert next(s for s in pub["services"] if s["name"] == "Fön")["seats"] == 5
    await _new_guest(cl)
    day, t = await _free(cl, lid, "Fön")
    body = _body(day, t[2], services=["Fön"], party=3)
    assert (await cl.post(f"/v1/listings/{lid}/book", json={**body, "party": 6})).status_code == 422
    assert (await cl.post(f"/v1/listings/{lid}/book", json={**body, "services": ["Fön", "Saç kesimi"], "party": 1})).status_code == 422
    assert (await cl.post(f"/v1/listings/{lid}/book", json={**body, "services": ["Saç kesimi"]})).status_code == 422   # grup degil
    r = await cl.post(f"/v1/listings/{lid}/book", json=body)
    assert r.status_code == 200, r.text
    b = (await _mine(cl))[r.json()["booking_id"]]
    assert b["party"] == 3 and b["price_try"] == 600

    await _new_guest(cl)
    assert (await _slots(cl, lid, day, "Fön"))[t[2]] == {"time": t[2], "free": True, "left": 2}
    assert not (await _slots(cl, lid, day, "Fön", party=3))[t[2]]["free"]
    assert not (await _slots(cl, lid, day))[t[2]]["free"]                         # seans takvimde tek yer tutar
    assert (await cl.post(f"/v1/listings/{lid}/book", json=body)).status_code == 409
    r2 = await cl.post(f"/v1/listings/{lid}/book", json={**body, "party": 2})
    assert r2.status_code == 200, r2.text
    assert (await _slots(cl, lid, day, "Fön"))[t[2]]["left"] == 0

    await _as(cl, biz)
    for x in (r, r2):
        assert (await cl.post(f"/v1/bookings/{x.json()['booking_id']}/decide", json={"accept": True})).status_code == 200
    # isletme de elle kisi yazar; dolu seansa sigmaz, bos saate yazilir
    own = {"listing_id": lid, "services": [{"name": "Fön", "minutes": 30}], "day": day, "time": t[2], "name": "Zehra Hanım", "party": 2}
    assert (await cl.post("/v1/calendar", json=own)).status_code == 409
    assert (await cl.post("/v1/calendar", json={**own, "time": t[6]})).status_code == 200
    assert sorted(x.get("party", 1) for x in (await _cal(cl, lid, day))["rows"]) == [2, 2, 3]
    # grup butun halde tasinir
    assert (await cl.post(f"/v1/bookings/{r.json()['booking_id']}/move", json={"day": day, "time": t[6]})).status_code == 200


async def test_extras_gap_hours_and_rates(client):  # noqa: F811
    cl = client
    soon = datetime.now(TZ).date()
    special = next(d for i in range(5, 12) if (d := soon + timedelta(days=i)).isoweekday() == 7)   # sayfa pazar kapali; asagida denenen ucuncu bos gune denk gelmez
    biz, jid, lid = await _page(
        cl, days=[1, 2, 3, 4, 5, 6], services=_svc("Fön", when={"from": "14:00"}), gap=30, special=[{"date": special.isoformat(), "open": "10:00", "close": "12:00"}],
        extras=[{"name": "Saç bakım maskesi", "price_try": 100, "minutes": 30, "only": ["Saç kesimi"]}, {"name": "Kahve ikramı"}],
        rates=[{"days": [], "from": "14:00", "to": "20:00", "percent": 20}])
    b = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["booking"]
    assert [e["name"] for e in b["extras"]] == ["Saç bakım maskesi", "Kahve ikramı"]
    assert "14:00" in next(s for s in b["services"] if s["name"] == "Fön")["when_text"]
    assert set(await _slots(cl, lid, special.isoformat())) == {"10:00", "10:30", "11:00", "11:30"}      # ozel gunde acik
    await _new_guest(cl)
    day, _ = await _free(cl, lid)
    assert min(await _slots(cl, lid, day, "Fön")) == "14:00"
    s = await _slots(cl, lid, day)
    assert "rate" not in s["10:00"] and s["15:00"]["rate"] == 20
    assert (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, "11:00", services=["Fön"]))).status_code == 422
    assert (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, "15:00", services=["Fön"], extras=["Saç bakım maskesi"]))).status_code == 409
    r = await cl.post(f"/v1/listings/{lid}/book", json=_body(day, "15:00", extras=["Saç bakım maskesi"]))
    assert r.status_code == 200, r.text
    bid = r.json()["booking_id"]
    m = (await _mine(cl))[bid]
    assert m["minutes"] == 60 and m["price_try"] == 480 + 100 and "Saç bakım maskesi" in m["services"]   # ek hizmete saat farki yok
    s = await _slots(cl, lid, day)
    assert [s[x]["free"] for x in ("14:00", "14:30", "15:30", "16:00", "16:30")] == [True, False, False, False, True]   # 30 dk ara
    # saat degisirken ek hizmet korunur
    r = await cl.post(f"/v1/bookings/{bid}/move", json={"day": day, "time": "10:00"})
    assert r.status_code == 200, r.text
    m = (await _mine(cl))[r.json()["booking_id"]]
    assert m["minutes"] == 60 and m["price_try"] == 400 + 100


async def test_repeat_books_same_hour_and_is_decided_together(client):  # noqa: F811
    cl = client
    biz, jid, lid = await _page(cl)
    await _new_guest(cl)
    day, t = await _free(cl, lid)
    body = _body(day, t[2], repeat={"every": 7, "count": 4})
    assert (await cl.post(f"/v1/listings/{lid}/book", json=body)).status_code == 409        # kapali gelir
    await _as(cl, biz)
    await _save(cl, jid, repeat_max=4)
    # ikinci hafta dolu
    third = (date.fromisoformat(day) + timedelta(days=14)).isoformat()
    own = {"listing_id": lid, "services": [{"name": "Saç kesimi", "minutes": 30}], "day": third, "time": t[2], "name": "Fatma Hanım"}
    assert (await cl.post("/v1/calendar", json=own)).status_code == 200

    cust = await _new_guest(cl)
    q = {"services": "Saç kesimi", "day": day, "time": t[2], "every": 7, "count": 4}
    v = (await cl.get(f"/v1/listings/{lid}/repeat", params=q)).json()["days"]
    assert [x["free"] for x in v] == [True, True, False, True] and v[2]["date"] == third
    assert (await cl.get(f"/v1/listings/{lid}/repeat", params={**q, "count": 12})).status_code == 422
    r = (await cl.post(f"/v1/listings/{lid}/book", json=body)).json()
    assert r["count"] == 3 and [x["date"] for x in r["missed"]] == [third]
    mine = await _mine(cl)
    assert len(mine) == 3 and len({b["series"] for b in mine.values()}) == 1
    # sayfanin sinirini asan, ayri istek olarak yine 2 bekleyenle sinirli
    assert (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[6]))).status_code == 429

    await _as(cl, biz)
    r = await cl.post(f"/v1/bookings/{r['booking_id']}/decide?series=true", json={"accept": True})
    assert r.json()["count"] == 3, r.text
    await _as(cl, cust)
    mine = await _mine(cl)
    assert {b["status"] for b in mine.values()} == {"confirmed"}
    r = await cl.post(f"/v1/bookings/{next(iter(mine))}/cancel?series=true")
    assert r.json()["count"] == 3, r.text


async def test_waitlist_tells_when_a_place_opens(client):  # noqa: F811
    cl = client
    biz, jid, lid = await _page(cl, open="10:00", close="11:00", **{"break": None})
    await _new_guest(cl)
    day, t = await _free(cl, lid)
    wait = {"services": ["Saç kesimi"], "day": day, "name": "Elif", "phone": "0536 111 22 33", "consent": True}
    assert (await cl.post(f"/v1/listings/{lid}/wait", json=wait)).status_code == 409        # kapali gelir
    await _as(cl, biz)
    await _save(cl, jid, open="10:00", close="11:00", waitlist=True, **{"break": None})
    ids = [(await cl.post("/v1/calendar", json={"listing_id": lid, "services": [{"name": "Saç kesimi", "minutes": 30}], "day": day, "time": x,
                                                "name": "Fatma Hanım"})).json()["booking_id"] for x in t]
    cust = await _new_guest(cl)
    assert (await cl.post(f"/v1/listings/{lid}/wait", json=wait)).status_code == 200
    assert (await cl.post(f"/v1/listings/{lid}/wait", json={**wait, "name": "Elif K."})).status_code == 200   # ayni gun: gunceller
    w = (await cl.get("/v1/bookings")).json()["waits"]
    assert len(w) == 1 and not w[0]["open"] and "contact" not in w[0]
    await _new_guest(cl)
    assert (await cl.get("/v1/bookings")).json()["waits"] == []                             # baskasi gormez
    assert (await cl.delete(f"/v1/waits/{w[0]['id']}")).status_code == 404

    await _as(cl, biz)
    own = (await _cal(cl, lid, day))["waits"]
    assert own[0]["contact"] == {"name": "Elif K.", "phone": "+905361112233"} and not own[0]["open"]
    await cl.post(f"/v1/bookings/{ids[0]}/cancel")
    assert (await _cal(cl, lid, day))["waits"][0]["open"]
    await _as(cl, cust)
    assert (await cl.get("/v1/bookings")).json()["waits"][0]["open"]
    assert (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[0]))).status_code == 200
    assert (await cl.get("/v1/bookings")).json()["waits"] == []                             # randevuyu alinca siradan cikar


async def test_deposit_goes_to_business_account_after_confirm(client):  # noqa: F811
    cl = client
    biz, jid, lid = await _page(cl)
    dep = {"deposit": {"kind": "percent", "value": 25}, "deposit_account": ACC}
    for bad in ({"deposit": dep["deposit"]}, {**dep, "deposit_account": {**ACC, "iban": IBAN[:-1] + "7"}}, {**dep, "deposit": {"kind": "percent", "value": 101}}):
        assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, **bad}})).status_code == 422
    await _save(cl, jid, **dep)
    pub = await cl.get(f"/v1/listings/{lid}")
    assert pub.json()["listing"]["booking"]["deposit"] == dep["deposit"]
    cust = await _new_guest(cl)
    for x in (pub, await cl.get(f"/v1/listings/{lid}")):
        assert "7841" not in x.text and "Örnek Kuaför Ltd" not in x.text                    # hesap sayfada yok
    day, t = await _free(cl, lid)
    bid = (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[2]))).json()["booking_id"]
    assert "deposit" not in (await _mine(cl))[bid]                                          # onaydan once yok
    await _as(cl, biz)
    assert (await cl.post(f"/v1/bookings/{bid}/deposit", json={"paid": True})).status_code == 404
    await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})
    row = (await _cal(cl, lid, day))["rows"][0]
    assert row["deposit"] == {"amount_try": 100, "paid": False}
    await _as(cl, cust)
    assert (await _mine(cl))[bid]["deposit"] == {"amount_try": 100, "paid": False, "iban": ACC["iban"], "holder": ACC["holder"]}
    assert (await cl.post(f"/v1/bookings/{bid}/deposit", json={"paid": True})).status_code == 404   # musteri isaretleyemez

    # hesap degisir: odenmemis kapora yeni hesabi, eski tutari gosterir
    await _as(cl, biz)
    await _save(cl, jid, deposit={"kind": "try", "value": 250}, deposit_account={**ACC, "holder": "Yeni Alıcı"})
    await _as(cl, cust)
    assert (await _mine(cl))[bid]["deposit"]["holder"] == "Yeni Alıcı" and (await _mine(cl))[bid]["deposit"]["amount_try"] == 100
    await _as(cl, biz)
    assert (await cl.post(f"/v1/bookings/{bid}/deposit", json={"paid": True})).status_code == 200
    # odenen kapora saat degisince de odenmis kalir
    await _as(cl, cust)
    assert (await _mine(cl))[bid]["deposit"] == {"amount_try": 100, "paid": True}
    new = (await cl.post(f"/v1/bookings/{bid}/move", json={"day": day, "time": t[6]})).json()["booking_id"]
    await _as(cl, biz)
    await cl.post(f"/v1/bookings/{new}/decide", json={"accept": True})
    await _as(cl, cust)
    assert (await _mine(cl))[new]["deposit"] == {"amount_try": 100, "paid": True}
