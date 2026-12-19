"""Bayi (044), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Bag iki tarafin onayiyla kurulur (marka davet eder, bayi kendi kurumuyla kabul eder). Bayinin verisi bayide
kalir; marka satis ozetini yalniz bayi izin verirse gorur. Marka katalog acar, bayi gorur. Sayfalarda
"yetkili bayisi" ve "Bayileri" gorunur; bag bitince kaybolur.
"""
from tests.test_auth_db import _account
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_org_branches_db import _page
from tests.test_orgs_db import _jar, _use
from tests.test_phone_db import client  # noqa: F401,F811
from tests.test_phone_db import pytestmark  # noqa: F401


async def _org(cl, kind: str, name: str) -> str:
    r = await cl.post("/v1/orgs", json={"type": kind, "name": name})
    assert r.status_code == 200, r.text
    return r.json()["org"]["id"]


async def test_dealer_link(client):
    from tests.test_booking_db import SETUP

    cl = client
    # Marka: kurum, sayfa (katalog), davet
    await _account(cl)
    brand = await _org(cl, "anonim", "Marka AŞ")
    assert (await cl.post(f"/v1/orgs/{brand}/act")).status_code == 200
    _, bpage = await _page(cl, {**SETUP, "business_name": "Marka Merkez"})
    v = (await cl.get("/v1/org/links")).json()
    assert v["dealers"] == [] and v["brands"] == [] and v["catalog"]["listing_id"] is None
    assert [p["id"] for p in v["catalog"]["pages"]] == [bpage]
    assert (await cl.put("/v1/org/dealer-catalog", json={"listing_id": bpage})).status_code == 200
    r = await cl.post("/v1/org/dealers", json={"label": "Samsun bayisi"})
    assert r.status_code == 200, r.text
    token = r.json()["url"].rsplit("/", 1)[1]
    v = (await cl.get("/v1/org/links")).json()
    assert v["catalog"]["listing_id"] == bpage and v["dealers"][0]["status"] == "invited"
    # Marka kendi bayisi olamaz
    assert (await cl.post("/v1/orgs/self")).status_code == 200
    r = await cl.post("/v1/orgs/dealer-invites/accept", json={"token": token, "org_id": brand})
    assert r.status_code == 422, r.text
    brand_jar = _jar(cl)

    # Bayi: kurumu yoksa once kurar; kendi kurumuyla kabul eder
    await _account(cl)
    p = (await cl.post("/v1/orgs/dealer-invites/peek", json={"token": token})).json()
    assert p["brand"] == "Marka AŞ" and p["label"] == "Samsun bayisi" and p["orgs"] == []
    dealer = await _org(cl, "limited", "Bayi Ltd")
    p = (await cl.post("/v1/orgs/dealer-invites/peek", json={"token": token})).json()
    assert [o["id"] for o in p["orgs"]] == [dealer]
    assert (await cl.post("/v1/orgs/dealer-invites/accept", json={"token": token})).status_code == 422
    r = await cl.post("/v1/orgs/dealer-invites/accept", json={"token": token, "org_id": dealer})
    assert r.status_code == 200, r.text
    # tek kullanimlik
    assert (await cl.post("/v1/orgs/dealer-invites/peek", json={"token": token})).status_code == 404

    # Bayi adina: marka, katalog (markanin onerdigi fiyat), sayfasi
    assert (await cl.post(f"/v1/orgs/{dealer}/act")).status_code == 200
    v = (await cl.get("/v1/org/links")).json()
    assert [b["name"] for b in v["brands"]] == ["Marka AŞ"] and v["brands"][0]["share_sales"] is False
    link = v["brands"][0]["id"]
    c = (await cl.get(f"/v1/org/links/{link}/catalog")).json()
    assert c["brand"] == "Marka AŞ" and {"name": "Saç kesimi", "price_try": 400} in c["items"]
    _, dpage = await _page(cl, {**SETUP, "business_name": "Bayi Kuaför"})
    dealer_jar = _jar(cl)

    # Herkese acik: bayinin sayfasinda yetkili bayisi, markanin sayfasinda bayileri
    cl.cookies.clear()
    dp = (await cl.get(f"/v1/listings/{dpage}")).json()["listing"]
    facts = next(b for b in dp["screen"]["head"] if b["type"] == "facts")["rows"]
    assert {"k": "Yetkili bayisi", "v": "Marka AŞ"} in facts
    bp = (await cl.get(f"/v1/listings/{bpage}")).json()["listing"]
    links = next(b for b in bp["screen"]["blocks"] if b.get("id") == "dealers")
    assert [(i["href"], i["label"]) for i in links["items"]] == [(f"/is/{dpage}", "Bayi Ltd")]

    # Marka satis ozetini izin olmadan goremez; bayi izin verince gorur
    _use(cl, brand_jar)
    assert (await cl.post(f"/v1/orgs/{brand}/act")).status_code == 200
    d = (await cl.get("/v1/org/links")).json()["dealers"][0]
    assert d["name"] == "Bayi Ltd" and d["status"] == "active" and "sales_30d" not in d
    # marka bayinin izin alanini degistiremez
    assert (await cl.post(f"/v1/org/links/{link}/share", json={"sales": True})).status_code == 404
    brand_jar = _jar(cl)
    _use(cl, dealer_jar)
    assert (await cl.post(f"/v1/org/links/{link}/share", json={"sales": True})).status_code == 200
    _use(cl, brand_jar)
    d = (await cl.get("/v1/org/links")).json()["dealers"][0]
    assert d["sales_30d"] == {"orders": 0, "fulfilled": 0}

    # Ucuncu bir kurum bagi bitiremez
    await _account(cl)
    other = await _org(cl, "limited", "Başka Ltd")
    await cl.post(f"/v1/orgs/{other}/act")
    assert (await cl.delete(f"/v1/org/links/{link}")).status_code == 404
    assert (await cl.get(f"/v1/org/links/{link}/catalog")).json()["items"] == []

    # Bayi bagi bitirir: sayfalardan kalkar
    _use(cl, dealer_jar)
    assert (await cl.delete(f"/v1/org/links/{link}")).status_code == 200
    assert (await cl.get("/v1/org/links")).json()["brands"] == []
    cl.cookies.clear()
    dp = (await cl.get(f"/v1/listings/{dpage}")).json()["listing"]
    assert "dealers" not in dp["business"]
    bp = (await cl.get(f"/v1/listings/{bpage}")).json()["listing"]
    assert not any(b.get("id") == "dealers" for b in bp["screen"]["blocks"])
