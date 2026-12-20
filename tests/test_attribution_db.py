"""Kaynak takibi ve iki tarafli sonuc onayi uctan uca (056 yuklu test veritabani gerekir).

Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL). 056 yuklu degilse testler atlanir.
Akis: reklam baglantisiyla inis (anonim sayac) -> cerez izni -> randevu (kaynak ve yeni musteri kayda gecer) ->
isletme onaylar -> randevu saati gecer -> iki taraf "geldi" der -> sonuc kesinlesir.
"""
import httpx
import psycopg
import pytest

from tests.test_booking_db import SETUP, _as, _new_guest
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture(autouse=True)
def _needs_056():
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regclass('core.results')").fetchone()[0]:
            pytest.skip("056_attribution.sql yuklu degil")


async def _page(cl) -> tuple[str, str, str]:
    biz = await _new_guest(cl)
    r = await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    jid = r.json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return biz, jid, r.json()["listing_id"]


async def _book(cl, lid, phone):
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).json()
    day = next(x["date"] for x in s["days"] if x["free"])
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()
    slot = next(x["time"] for x in s["slots"] if x["free"])
    r = await cl.post(f"/v1/listings/{lid}/book", json={"services": ["Saç kesimi"], "day": day, "time": slot,
                                                         "name": "Ayşe", "phone": phone, "note": "", "consent": True})
    assert r.status_code == 200, r.text
    return r.json()["booking_id"]


async def _off(cl, biz, jid):
    """Sayfayi kapat: diger testlerin "yakindaki sayfalar" listesini doldurmasin."""
    await _as(cl, biz)
    assert (await cl.post(f"/v1/jobs/{jid}/booking/off")).json()["published"] is False


def _make_due(bid):
    """Randevu saati gecmis gibi: cevap penceresi acik."""
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.results SET opens_at = now() - interval '1 minute', ends_at = now() - interval '1 minute'
                      WHERE ref_id = %s""", (bid,))


async def test_ad_landing_consent_booking_and_both_sides_confirm(client):  # noqa: F811
    from app.main import app
    cl = client
    biz, jid, lid = await _page(cl)
    url = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert url["share_url"].endswith("?k=p")                         # paylasilan bag "kendi linkin" isaretli

    # 1) reklam baglantisiyla inis: izin yokken cerez yazilmaz, inis anonim sayilir; yonlendirme ikinci kez sayilmaz
    tag = "t" + lid.replace("-", "")[:10]
    q = f"utm_source=instagram&utm_campaign={tag}&fbclid=ABC"

    def landings():
        with psycopg.connect(ADMIN) as c:
            return c.execute("SELECT coalesce(sum(landings), 0) FROM core.touch_daily WHERE key LIKE %s",
                             (f"%{tag}%",)).fetchone()[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as anon:
        r = await anon.get(f"/is/{lid}?{q}", follow_redirects=True)
        assert r.status_code == 200 and "n3_lt" not in anon.cookies and "n3_ft" not in anon.cookies
    assert landings() == 1

    # 2) musteri: izin verir (serit), kaynak cerezleri yazilir; reddeden icin yazilmaz
    cust = await _new_guest(cl)
    r = await cl.post("/v1/attribution/consent", json={"accept": False, "query": "?" + q})
    assert r.status_code == 200 and cl.cookies.get("n3_rz") == "0" and not cl.cookies.get("n3_lt")
    r = await cl.post("/v1/attribution/consent", json={"accept": True, "query": "?" + q,
                                                        "referrer": "https://l.instagram.com/"})
    assert r.status_code == 200 and cl.cookies.get("n3_rz") == "1" and cl.cookies.get("n3_lt")
    bid = await _book(cl, lid, "0532 777 88 99")

    # 3) isletme onaylar; sonuc kaydi kurulur, kaynak ve yeni musteri yalniz isletmeye gorunur
    await _as(cl, biz)
    assert (await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})).json()["status"] == "confirmed"
    req = next(b for b in (await cl.get(f"/v1/jobs/{jid}/booking")).json()["requests"] if b["id"] == bid)
    res = req["result"]
    assert res["party"] == "provider" and res["state"] == "open" and res["new_customer"] is True
    assert res["source_label"] == "Dış bağlantı · Instagram" and not res["can_answer"]   # saat gelmedi
    assert (await cl.post(f"/v1/results/{res['result_id']}/attest", json={"answer": "done"})).status_code == 409

    # 4) saat gecti: iki taraf da "cevap bekliyor" listesinde
    _make_due(bid)
    pend = (await cl.get("/v1/results/pending")).json()["items"]
    mine = next(p for p in pend if p["result_id"] == res["result_id"])
    assert mine["party"] == "provider" and mine["business"] == "Deneme Kuaför" and mine["source_label"] == "Randevu"
    me = (await cl.get("/v1/me")).json()
    blk = next(b for b in me["screen"]["blocks"] if b["type"] == "results_pending")   # panelde en ustte sorulur
    assert blk["title"] == "Gerçekleşti mi?" and any(x["result_id"] == res["result_id"] for x in blk["data"])
    r = await cl.post(f"/v1/results/{res['result_id']}/attest", json={"answer": "done"})
    assert r.status_code == 200 and r.json()["state"] == "open", r.text
    # cevap degistirilemez; 10 dakika icinde geri alinabilir
    assert (await cl.post(f"/v1/results/{res['result_id']}/attest", json={"answer": "not_done"})).status_code == 409
    req = next(b for b in (await cl.get("/v1/bookings")).json()["requests"] if b["id"] == bid)
    assert req["result"]["my_answer"] == "done" and req["result"]["can_withdraw"] is True

    # 5) baskasi bu sonuca cevap veremez
    await _new_guest(cl)
    assert (await cl.post(f"/v1/results/{res['result_id']}/attest", json={"answer": "done"})).status_code == 404

    # 6) musteri: kaynagi ve yeni musteri bilgisini gormez, isletmenin cevabini gormez; "gittim" der -> kesin
    await _as(cl, cust)
    b = next(x for x in (await cl.get("/v1/bookings")).json()["bookings"] if x["id"] == bid)
    assert "source_label" not in b["result"] and "new_customer" not in b["result"] and b["result"]["can_answer"]
    r = await cl.post(f"/v1/results/{res['result_id']}/attest", json={"answer": "done"})
    assert r.status_code == 200 and r.json()["state"] == "confirmed", r.text
    assert (await cl.post(f"/v1/results/{res['result_id']}/attest", json={"answer": "withdrawn"})).status_code == 409

    await _off(cl, biz, jid)
    with psycopg.connect(ADMIN) as c:
        row = c.execute("SELECT touch ->> 'cls', touch ->> 'channel', new_customer, verdict FROM core.results WHERE id = %s",
                        (res["result_id"],)).fetchone()
    assert row == ("external", "instagram", True, "both")


async def test_customer_silence_after_reminder_counts_as_confirmation(client):  # noqa: F811
    """Anayasa 7.10 (v1.9): bir tarafin beyani + hatirlatmaya ragmen ötekinin itiraz etmemesi = sonuc."""
    cl = client
    biz, jid, lid = await _page(cl)
    await _new_guest(cl)
    bid = await _book(cl, lid, "0532 777 88 98")
    await _as(cl, biz)
    await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})
    _make_due(bid)
    rid = next(p for p in (await cl.get("/v1/results/pending")).json()["items"] if p["ref_id"] == bid)["result_id"]
    assert (await cl.post(f"/v1/results/{rid}/attest", json={"answer": "done"})).json()["state"] == "open"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        # musteri hatirlatildi mi? (cevap verilince karsi tarafa hatirlatma isi duser)
        assert c.execute("SELECT customer_nudges FROM core.results WHERE id = %s", (rid,)).fetchone()[0] >= 1
        c.execute("UPDATE core.results SET due_at = now() - interval '1 minute' WHERE id = %s", (rid,))
        c.execute("SELECT core.result_sweep(100)")
        st = c.execute("SELECT state, verdict FROM core.results WHERE id = %s", (rid,)).fetchone()
    assert st[0] == "confirmed" and st[1] == "silent_customer"
    await _off(cl, biz, jid)
