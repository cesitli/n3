"""Stok yerleri ve transfer uctan uca (020 + 060 yuklu test veritabani gerekir; N3_TEST_ADMIN_URL)."""
import psycopg
import pytest

from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture(autouse=True)
def _needs_060():
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regclass('core.stock_transfers')").fetchone()[0]:
            pytest.skip("060_stock_transfers.sql yuklu degil")


def _setup(name: str, stock: dict) -> dict:
    return {"business_name": name, "business_type": "diger", "contact": {"phone": "0362 123 45 67"}, "capabilities": ["order"],
            "services": [{"name": n, "price_try": 100, **({"stock": s} if s is not None else {})} for n, s in stock.items()],
            "days": [1, 2, 3, 4, 5], "open": "09:00", "close": "18:00",
            "place": {"city": "Samsun", "district": "Atakum"}}


async def _page(cl, text: str, setup: dict, *, new: bool = False) -> str:
    jid = (await cl.post("/v1/chat", json={"message": text, **({"new": True} if new else {})})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return r.json()["listing_id"]


def _stock(v: dict, place: str, item: str):
    for p in v["pages"]:
        if p["listing_id"] == place:
            return next(i for i in p["items"] if i["name"] == item)
    for d in v["depots"]:
        if d["id"] == place:
            return next((i for i in d["items"] if i["name"] == item), None)
    raise AssertionError(place)


async def test_depots_and_transfers_between_places(client):  # noqa: F811
    cl = await _guest(client)
    main = await _page(cl, "Dükkanım için randevu vereceğim", _setup("Merkez Dükkan", {"Krem": 10, "Havlu": None}))
    branch = await _page(cl, "Şubem için randevu vereceğim", _setup("Atakum Şube", {"Krem": 2, "Havlu": 5}), new=True)

    # depo: sayfasi yok; kalem serbest, gelisle acilir
    r = await cl.post("/v1/stock/depots", json={"name": "Ana depo"})
    assert r.status_code == 200, r.text
    depot = r.json()["id"]
    assert (await cl.post("/v1/stock/depots", json={"name": "ana depo"})).status_code == 409
    r = await cl.post(f"/v1/stock/depots/{depot}/moves", json={"item": "Krem", "kind": "restock", "qty": 40, "unit_cost_try": 30})
    assert r.status_code == 200 and r.json()["stock"] == 40, r.text
    await cl.post(f"/v1/stock/depots/{depot}/moves", json={"item": "Oksidan", "kind": "count", "qty": 3})
    assert (await cl.post(f"/v1/stock/depots/{depot}/moves", json={"item": "Oksidan", "kind": "waste", "qty": 9})).status_code == 409
    assert (await cl.put(f"/v1/stock/depots/{depot}/items", json={"item": "Oksidan", "min_stock": 3})).status_code == 200

    v = (await cl.get("/v1/stock")).json()
    assert [d["name"] for d in v["depots"]] == ["Ana depo"] and _stock(v, depot, "Oksidan")["low"] is True

    # depodan subeye transfer: kaynak hemen duser, hedef teslimde artar
    r = await cl.post("/v1/stock/transfers", json={"from_place": depot, "from_depot": True, "to_place": branch,
                                                   "items": [{"item": "Krem", "qty": 10}], "note": "teslim alan: Derya"})
    assert r.status_code == 200, r.text
    t1 = r.json()["id"]
    v = (await cl.get("/v1/stock")).json()
    assert _stock(v, depot, "Krem")["stock"] == 30 and _stock(v, branch, "Krem")["stock"] == 2
    assert _stock(v, branch, "Krem")["incoming"] == 10 and v["in_transit"] == 1
    assert v["transfers"][0]["from"] == "Ana depo" and v["transfers"][0]["to"] == "Atakum Şube"
    r = await cl.post(f"/v1/stock/transfers/{t1}/close", json={"receive": True})
    assert r.status_code == 200 and r.json()["state_label"] == "Teslim alındı", r.text
    assert (await cl.post(f"/v1/stock/transfers/{t1}/close", json={"receive": False})).status_code == 409
    v = (await cl.get("/v1/stock")).json()
    assert _stock(v, branch, "Krem")["stock"] == 12 and v["in_transit"] == 0

    # sayfadan sayfaya: stoksuz hedef kalem teslimle takibe girer; geri alinca mal kaynaga doner
    r = await cl.post("/v1/stock/transfers", json={"from_place": branch, "to_place": main,
                                                   "items": [{"item": "Havlu", "qty": 3}]})
    assert r.status_code == 200, r.text
    t2 = r.json()["id"]
    assert (await cl.post(f"/v1/stock/transfers/{t2}/close", json={"receive": False})).json()["state"] == "cancelled"
    v = (await cl.get("/v1/stock")).json()
    assert _stock(v, branch, "Havlu")["stock"] == 5 and _stock(v, main, "Havlu")["stock"] is None
    r = await cl.post("/v1/stock/transfers", json={"from_place": branch, "to_place": main, "items": [{"item": "Havlu", "qty": 3}]})
    await cl.post(f"/v1/stock/transfers/{r.json()['id']}/close", json={"receive": True})
    v = (await cl.get("/v1/stock")).json()
    assert _stock(v, main, "Havlu")["stock"] == 3 and _stock(v, branch, "Havlu")["stock"] == 2

    # kurallar: yetersiz stok, hedef sayfada olmayan kalem, ayni yer
    bad = await cl.post("/v1/stock/transfers", json={"from_place": branch, "to_place": main, "items": [{"item": "Krem", "qty": 99}]})
    assert bad.status_code == 409 and "Krem" in bad.json()["detail"]
    bad = await cl.post("/v1/stock/transfers", json={"from_place": depot, "from_depot": True, "to_place": main,
                                                     "items": [{"item": "Oksidan", "qty": 1}]})
    assert bad.status_code == 409 and "Oksidan" in bad.json()["detail"]
    assert (await cl.post("/v1/stock/transfers", json={"from_place": main, "to_place": main,
                                                       "items": [{"item": "Krem", "qty": 1}]})).status_code == 422
    # depoda mal varken kapanmaz
    assert (await cl.post(f"/v1/stock/depots/{depot}/archive", json={})).status_code == 409

    with psycopg.connect(ADMIN) as c:
        kinds = [k for (k,) in c.execute("""SELECT kind FROM core.stock_moves WHERE transfer_id = %s ORDER BY created_at""",
                                         (t2,)).fetchall()]
        assert kinds == ["transfer_out", "transfer_back"]
        # depo: gelis, sayim, transfer cikisi (eksiye dusen fire yazilmadi)
        assert c.execute("SELECT count(*) FROM core.stock_moves WHERE depot_id = %s", (depot,)).fetchone()[0] == 3
        # depoya gelen malin gideri ana sayfanin defterine (023)
        book = c.execute("""SELECT o.listing_id::text, o.amount_kurus FROM core.cash_outcomes o
                              JOIN core.stock_moves m ON m.id = o.ref_id WHERE o.source = 'stock' AND m.depot_id = %s""",
                         (depot,)).fetchall()
        assert book == [(main, 40 * 30 * 100)]
