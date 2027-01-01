"""Randevunun geri kalani (104): saat degistirme, elle randevu, iptal suresi, sorular, kisiye gore fiyat, cevrim ici gorusme,
kendiliginden onay, takvim ve .ics baglantisi. Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
from datetime import date, datetime, timedelta

import re
import psycopg
import pytest

from tests.test_booking_db import SETUP as KUAFOR
from tests.test_booking_db import _as, _new_guest
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
# baska ilde: "senin gibi isletmeler" listesini sayan denemelerin sayfalarina karismaz
SETUP = {**KUAFOR, "place": {"city": "Ordu", "district": "Altınordu"}}
MEET = "https://meet.google.com/abc-defg-hij"


async def _page(cl, **extra):
    biz = await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, **extra}, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return biz, jid, r.json()["listing_id"]


async def _free(cl, lid, svc="Saç kesimi", skip=2, **q):
    """(gun, saat): birkac gun sonraki bos saatler."""
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": svc, **q})).json()
    day = [x["date"] for x in s["days"] if x["free"]][skip]
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": svc, "day": day, **q})).json()
    return day, [x["time"] for x in s["slots"] if x["free"]]


def _body(day, t, **k):
    return {"services": ["Saç kesimi"], "day": day, "time": t, "name": "Ayşe", "phone": "0532 111 22 33", "note": "", "consent": True, **k}


async def _cal(cl, lid, day):
    r = await cl.get("/v1/calendar", params={"listing_id": lid, "start": day, "end": day})
    assert r.status_code == 200, r.text
    return r.json()


async def test_customer_asks_for_new_time_and_old_one_stays_until_owner_accepts(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl)
    cust = await _new_guest(cl)
    day, t = await _free(cl, lid)
    bid = (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[0]))).json()["booking_id"]
    await _as(cl, biz)
    assert (await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})).status_code == 200

    await _as(cl, cust)
    s = (await cl.get(f"/v1/bookings/{bid}/slots", params={"day": day})).json()
    assert t[0] in [x["time"] for x in s["slots"] if x["free"]]        # kendi saati dolu sayilmaz
    r = await cl.post(f"/v1/bookings/{bid}/move", json={"day": day, "time": t[4]})
    assert r.status_code == 200 and r.json()["asked"], r.text
    new = r.json()["booking_id"]
    mine = {b["id"]: b for b in (await cl.get("/v1/bookings")).json()["bookings"]}
    assert mine[bid]["status"] == "confirmed" and mine[new]["status"] == "pending" and mine[new]["moves_at"] == mine[bid]["starts_at"]
    # fikrini degistirir: yeni istek eskisinin yerine gecer, asil randevu durur
    r = await cl.post(f"/v1/bookings/{new}/move", json={"day": day, "time": t[6]})
    assert r.status_code == 200, r.text
    last = r.json()["booking_id"]
    mine = {b["id"]: b for b in (await cl.get("/v1/bookings")).json()["bookings"]}
    assert mine[new]["status"] == "cancelled" and mine[last]["moves_at"] == mine[bid]["starts_at"]

    # baskasi degistiremez
    await _new_guest(cl)
    assert (await cl.post(f"/v1/bookings/{bid}/move", json={"day": day, "time": t[8]})).status_code == 404

    await _as(cl, biz)
    assert (await cl.post(f"/v1/bookings/{last}/decide", json={"accept": True})).status_code == 200
    v = await _cal(cl, lid, day)
    assert [(b["id"], b["status"]) for b in v["rows"] if b["status"] == "confirmed"] == [(last, "confirmed")]
    assert bid not in [b["id"] for b in v["rows"]]                       # yerine yenisi gecen kayit iptal sayilmaz
    await _as(cl, cust)
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()
    assert t[0] in [x["time"] for x in s["slots"] if x["free"]]         # eski saat bosaldi


async def test_owner_moves_and_adds_bookings(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl)
    cust = await _new_guest(cl)
    day, t = await _free(cl, lid)
    bid = (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[0]))).json()["booking_id"]
    # baskasinin takvimine yazilamaz
    own = {"listing_id": lid, "services": [{"name": "Gelin saçı provası", "minutes": 60, "price_try": 900}], "day": day, "time": t[4],
           "name": "Fatma Hanım", "phone": "0533 222 33 44", "note": "Telefonla aradı"}
    assert (await cl.post("/v1/calendar", json=own)).status_code == 404

    await _as(cl, biz)
    await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})
    r = await cl.post("/v1/calendar", json=own)
    assert r.status_code == 200, r.text
    add = r.json()["booking_id"]
    assert (await cl.post("/v1/calendar", json=own)).status_code == 409                     # cakisir
    assert (await cl.post("/v1/calendar", json={**own, "phone": "12"})).status_code == 422
    # musterisiz randevu saati kapatir, ozet sayilara girer
    v = await _cal(cl, lid, day)
    row = next(b for b in v["rows"] if b["id"] == add)
    assert row["manual"] and row["contact"]["name"] == "Fatma Hanım" and row["can_move"]
    assert v["summary"]["confirmed"] == 2 and v["summary"]["income_try"] == 1300 and v["summary"]["minutes"] == 90
    assert (await _free(cl, lid))[1].count(t[4]) == 0

    # isletme saati degistirir: dolu saat olmaz, bos saat hemen gecer; musteri eskisini ve yenisini gorur
    assert (await cl.post(f"/v1/bookings/{bid}/move", json={"day": day, "time": t[4]})).status_code == 409
    assert (await cl.post(f"/v1/bookings/{bid}/move", json={"day": day, "time": t[2]})).json()["status"] == "confirmed"
    await _as(cl, cust)
    b = (await cl.get("/v1/bookings")).json()["bookings"][0]
    assert b["starts_at"][11:16] == t[2] and b["moved_from"][11:16] == t[0] and b["can_cancel"]
    assert "contact" not in b and add not in str((await cl.get("/v1/bookings")).json())

    await _as(cl, biz)
    assert (await cl.post(f"/v1/bookings/{add}/cancel")).status_code == 200
    assert (await cl.get("/v1/screen?at=home")).status_code in (200, 404)


async def test_questions_prices_and_cancel_notice(client):  # noqa: F811
    cl = client
    base = {"questions": [{"label": "Saçınız boyalı mı?", "required": True, "options": ["Evet", "Hayır"]}, {"label": "Eklemek istediğin var mı?"}],
            "resources": [{"name": "Ayşe", "prices": {"Saç kesimi": 550}}, {"name": "Can"}], "cancel_notice": 2880}
    biz, jid, lid = await _page(cl, **base)
    # kisisel bilgi soran soru yayinlanamaz
    bad = {**SETUP, "questions": [{"label": "TC kimlik numaran nedir?"}]}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": bad})
    assert r.status_code == 422 and "sorulamaz" in r.text

    pub = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["booking"]
    assert pub["questions"][0]["options"] == ["Evet", "Hayır"] and pub["cancel_notice"] == 2880 and pub["resources"][0]["prices"] == {"Saç kesimi": 550}
    cust = await _new_guest(cl)
    day, t = await _free(cl, lid, skip=0)
    r = await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[-1]))
    assert r.status_code == 422 and "boyalı" in r.text
    r = await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[-1], answers=[{"q": "Saçınız boyalı mı?", "a": "Belki"}]))
    assert r.status_code == 422
    r = await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[-1], resource="ayse", answers=[{"q": "Saçınız boyalı mı?", "a": "Evet"}, {"q": "Uydurma", "a": "x"}]))
    assert r.status_code == 200, r.text
    bid = r.json()["booking_id"]

    await _as(cl, biz)
    row = next(b for b in (await _cal(cl, lid, day))["rows"] if b["id"] == bid)
    assert row["price_try"] == 550 and row["contact"]["answers"] == [{"q": "Saçınız boyalı mı?", "a": "Evet"}]
    await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})

    # sure gecti: musteri iptal edemez, isletme edebilir
    await _as(cl, cust)
    b = (await cl.get("/v1/bookings")).json()["bookings"][0]
    assert not b["can_cancel"] and not b["can_move"] and b["cancel_until"]
    assert (await cl.post(f"/v1/bookings/{bid}/cancel")).status_code == 409
    assert (await cl.post(f"/v1/bookings/{bid}/move", json={"day": day, "time": t[0]})).status_code == 409
    await _as(cl, biz)
    assert (await cl.post(f"/v1/bookings/{bid}/cancel")).status_code == 200


async def test_auto_confirm_is_owner_choice_and_limited_per_customer(client):  # noqa: F811
    cl = client
    biz, jid, lid = await _page(cl)
    cust = await _new_guest(cl)
    day, t = await _free(cl, lid)
    r = await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[0]))
    assert r.json()["status"] == "pending"                               # kapali gelir
    await _as(cl, biz)
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "auto": True}, "publish": True})
    assert r.status_code == 200, r.text

    other = await _new_guest(cl)
    got = [(await cl.post(f"/v1/listings/{lid}/book", json=_body(day, x, phone="0535 111 22 33"))).json() for x in (t[2], t[4], t[6])]
    assert [g["status"] for g in got] == ["confirmed", "confirmed", "pending"]    # ucuncusu elle onaylanir
    r = (await cl.post(f"/v1/bookings/{got[0]['booking_id']}/move", json={"day": day, "time": t[8]})).json()
    assert r["status"] in ("confirmed", "pending")
    assert (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[4], phone="0535 111 22 33"))).status_code == 409
    await _as(cl, biz)
    rows = {b["id"]: b for b in (await _cal(cl, lid, day))["rows"]}
    assert rows[got[1]["booking_id"]]["auto"] and rows[got[2]["booking_id"]]["status"] == "pending"
    assert cust != other
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT count(*) FROM core.events WHERE kind = 'booking_requested' AND payload ->> 'auto' = 'true' "
                         "AND payload ->> 'listing_id' = %s", (lid,)).fetchone()[0] >= 2


async def test_online_link_only_for_confirmed_customer(client):  # noqa: F811
    cl = client
    r = {"online": ["Fön"], "meet_url": MEET}
    biz, jid, lid = await _page(cl, **r)
    assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "online": ["Fön"], "meet_url": "https://kotu.example/x"}})).status_code == 422
    pub = await cl.get(f"/v1/listings/{lid}")
    assert MEET not in pub.text and pub.json()["listing"]["booking"]["online"] == ["Fön"]
    cust = await _new_guest(cl)
    day, t = await _free(cl, lid, "Fön")
    a = (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[0], services=["Fön"]))).json()["booking_id"]
    b = (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[2]))).json()["booking_id"]
    assert MEET not in (await cl.get("/v1/bookings")).text
    assert (await cl.get(f"/v1/bookings/{a}/takvim.ics")).status_code == 404   # onaylanmadan takvime eklenmez
    await _as(cl, biz)
    for x in (a, b):
        await cl.post(f"/v1/bookings/{x}/decide", json={"accept": True})
    await _as(cl, cust)
    mine = {x["id"]: x for x in (await cl.get("/v1/bookings")).json()["bookings"]}
    assert mine[a]["meet_url"] == MEET and "meet_url" not in mine[b]
    ics = await cl.get(f"/v1/bookings/{a}/takvim.ics")
    assert ics.status_code == 200 and "BEGIN:VALARM" in ics.text and MEET in ics.text.replace("\r\n ", "")
    # baglanti degisince gelecekteki randevu yenisini alir
    await _as(cl, biz)
    new = "https://zoom.us/j/123456789"
    assert (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**SETUP, "online": ["Fön"], "meet_url": new}, "publish": True})).status_code == 200
    await _as(cl, cust)
    assert {x["id"]: x for x in (await cl.get("/v1/bookings")).json()["bookings"]}[a]["meet_url"] == new


async def test_calendar_feed_is_revocable_and_hides_people(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl)
    day, t = await _free(cl, lid)
    await cl.post("/v1/calendar", json={"listing_id": lid, "services": [{"name": "Prova", "minutes": 30}], "day": day, "time": t[0],
                                        "name": "Fatma", "phone": "0533 222 33 44"})
    r = (await cl.post("/v1/calendar/link", json={"listing_id": lid})).json()
    path = r["url"].split("test", 1)[1]
    assert path.startswith("/takvim/") and path.endswith(".ics")
    cl.cookies.clear()                                                    # takvim uygulamasi oturumsuz okur
    f = await cl.get(path)
    assert f.status_code == 200 and f.headers["content-type"].startswith("text/calendar")
    numara = lambda x: "2223344" in re.sub(r"[^0-9\n]", "", x)  # noqa: E731  (bosluklu da yazilsa; "533" tek basina saatin icinde de gecer: 02:53:31)
    assert "SUMMARY:Prova" in f.text and "Fatma" not in f.text and not numara(f.text)
    assert f.text.count("BEGIN:VEVENT") == 1 and f"DTSTART:{day.replace('-', '')}T" in f.text
    await _as(cl, biz)
    r2 = (await cl.post("/v1/calendar/link", json={"listing_id": lid, "names": True})).json()
    assert (await cl.get(path)).status_code == 404                        # yenisi eskisini kapatir
    p2 = r2["url"].split("test", 1)[1]
    f = await cl.get(p2)
    assert "Fatma" in f.text and not numara(f.text)
    v = await _cal(cl, lid, day)
    assert v["link"]["names"] and "url" not in v["link"]
    await cl.post("/v1/calendar/link", json={"listing_id": lid, "on": False})
    assert (await cl.get(p2)).status_code == 404 and (await _cal(cl, lid, day))["link"] is None
    await _new_guest(cl)
    assert (await cl.get("/v1/calendar", params={"listing_id": lid, "start": day, "end": day})).status_code == 404
    assert (await cl.post("/v1/calendar/link", json={"listing_id": lid})).status_code == 404
    assert (await cl.get("/v1/calendar", params={"start": day, "end": str(date.fromisoformat(day) + timedelta(days=400))})).status_code == 422


async def test_person_price_gets_the_promotion_shown_on_page(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl, resources=[{"name": "Ayşe", "prices": {"Saç kesimi": 600}}])
    r = await cl.post("/v1/promos", json={"listing_id": lid, "title": "Yılbaşı", "kind": "percent", "value": 20, "days": 7})
    assert r.status_code == 200, r.text
    await _new_guest(cl)
    assert (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["booking"]["resources"][0]["prices"] == {"Saç kesimi": 480}
    day, t = await _free(cl, lid)
    assert (await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[0], resource="ayse"))).status_code == 200
    await _as(cl, biz)
    assert (await _cal(cl, lid, day))["rows"][0]["price_try"] == 480


async def test_manual_bookings_and_feed_follow_the_page_owner(client):  # noqa: F811
    """Misafir hesaba gecince: musterisi olmayan randevu ve takvim baglantisi da sayfayla gider."""
    cl = client
    _, jid, lid = await _page(cl)
    day, t = await _free(cl, lid)
    await cl.post("/v1/calendar", json={"listing_id": lid, "services": [{"name": "Prova", "minutes": 30}], "day": day, "time": t[0], "name": "Fatma"})
    path = (await cl.post("/v1/calendar/link", json={"listing_id": lid})).json()["url"].split("test", 1)[1]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        to = c.execute("INSERT INTO core.nodes (kind, name, visibility, status, source) VALUES ('person', 'Hedef', 'private', 'active', 'user') RETURNING id").fetchone()[0]
        c.execute("UPDATE core.nodes SET owner_id = id WHERE id = %s", (to,))
        me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (jid,)).fetchone()[0]
        c.execute("SELECT core.merge_guest(%s, %s)", (me, to))
        assert c.execute("SELECT owner_id FROM core.bookings WHERE listing_id = %s", (lid,)).fetchone()[0] == to
    assert "SUMMARY:Prova" in (await cl.get(path)).text


async def test_calendar_is_listed_among_tools(client):  # noqa: F811
    from app import agenda
    from app.screens.compose import tools_of

    assert tools_of({"calendar": {"today": 2, "pending": 1}})[0]["href"] == "/takvim"
    assert agenda.summary([])["confirmed"] == 0


def test_ics_lines_are_folded_and_escaped():
    from uuid import uuid4

    from app import agenda

    now = datetime(2026, 12, 25, 10, tzinfo=agenda.TZ)
    text = agenda.ics([agenda.event(uuid4(), now, now + timedelta(hours=1), "Şarkı, ğüzel; iş " * 8, stamp=now, note="a\nb")], "Deneme")
    assert all(len(x.encode()) <= 75 for x in text.split("\r\n"))
    flat = text.replace("\r\n ", "")
    assert "DTSTART:20261225T070000Z" in flat and "Şarkı\\, ğüzel\\; iş" in flat and "DESCRIPTION:a\\nb" in flat
