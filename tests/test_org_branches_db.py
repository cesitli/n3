"""Sube (043), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Sube kurumun icinde adli bir yerdir; kurumun sayfalari subelere baglanir. Bag sayfanin ozniteliginde degil ayri
bir bagdadir (yeniden yayinda kaybolmaz). Sayfada sube adi ve ayni kurumun obur subeleri gorunur. Sube
kapatilinca sayfalari subesiz kalir.
"""
from tests.test_auth_db import _account
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_orgs_db import _q
from tests.test_phone_db import client  # noqa: F401,F811
from tests.test_phone_db import pytestmark  # noqa: F401


async def _page(cl, setup: dict) -> tuple[str, str]:
    r = await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    jid = r.json()["intent_id"]
    assert jid, r.text
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return jid, r.json()["listing_id"]


async def test_branches(client):
    from tests.test_booking_db import SETUP

    cl = client
    await _account(cl)                # baska bir kisinin sayfasi (kuruma baglanamaz)
    _, other = await _page(cl, SETUP)
    await _account(cl)
    # Kurum adina calismadan sube yok
    assert (await cl.get("/v1/org/branches")).status_code == 409
    oid = (await cl.post("/v1/orgs", json={"type": "limited", "name": "Deneme Kuaför Ltd"})).json()["org"]["id"]
    assert (await cl.post(f"/v1/orgs/{oid}/act")).status_code == 200

    # Kurum adina iki sayfa (iki yer). Ikinci sayfa birincinin kopyasi (sohbet ikinci randevu sayfasini acmaz)
    j1, p1 = await _page(cl, SETUP)
    p2 = str(_q("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes, city, district)
                   SELECT owner_id, kind, 'Deneme Kuaför İlkadım', visibility, status, source, attributes, city, 'İlkadım'
                     FROM core.nodes WHERE id = %s RETURNING id""", p1)[0][0])
    assert {str(x[0]) for x in _q("SELECT owner_id FROM core.nodes WHERE id IN (%s, %s)", p1, p2)} == {oid}

    v = (await cl.get("/v1/org/branches")).json()
    assert v["branches"] == [] and {p["id"] for p in v["unassigned"]} == {p1, p2} and v["manage"] is True

    # Sube ac: ad zorunlu, kurumda tekil
    assert (await cl.post("/v1/org/branches", json={"name": "A"})).status_code == 422
    r = await cl.post("/v1/org/branches", json={"name": "Atakum", "city": "Samsun", "district": "Atakum"})
    assert r.status_code == 200, r.text
    b1 = r.json()["id"]
    assert (await cl.post("/v1/org/branches", json={"name": "atakum"})).status_code == 409
    b2 = (await cl.post("/v1/org/branches", json={"name": "İlkadım", "city": "Samsun", "district": "İlkadım"})).json()["id"]
    assert _q("SELECT count(*) FROM core.edges WHERE source_id IN (%s, %s) AND target_id = %s AND role = 'branch_of'",
              b1, b2, oid)[0][0] == 2

    # Sayfalari bagla; baska kurumun sayfasi baglanamaz
    assert (await cl.post(f"/v1/org/pages/{p1}/branch", json={"branch_id": b1})).status_code == 200
    assert (await cl.post(f"/v1/org/pages/{p2}/branch", json={"branch_id": b2})).status_code == 200
    v = (await cl.get("/v1/org/branches")).json()
    got = {b["name"]: [p["id"] for p in b["pages"]] for b in v["branches"]}
    assert got == {"Atakum": [p1], "İlkadım": [p2]} and v["unassigned"] == []
    assert next(b for b in v["branches"] if b["name"] == "Atakum")["where"] == "Samsun / Atakum"

    # Herkese acik sayfa: sube adi ve obur sube
    cl_jar = {c.name: c.value for c in cl.cookies.jar}
    cl.cookies.clear()
    page = (await cl.get(f"/v1/listings/{p1}")).json()["listing"]
    assert page["business"]["branch"]["name"] == "Atakum"
    head = page["screen"]["head"][0]
    assert "Atakum şubesi" in head["subtitle"]
    links = next(b for b in page["screen"]["blocks"] if b.get("id") == "branches")
    assert [(i["href"], i["label"]) for i in links["items"]] == [(f"/is/{p2}", "İlkadım şubesi")]
    for k, val in cl_jar.items():
        cl.cookies.set(k, val)

    # Yeniden yayin subeyi dusurmez
    r = await cl.post(f"/v1/jobs/{j1}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    v = (await cl.get("/v1/org/branches")).json()
    assert {b["name"]: [p["id"] for p in b["pages"]] for b in v["branches"]}["Atakum"] == [p1]

    # Duzenle; tasi; subeden cikar
    assert (await cl.put(f"/v1/org/branches/{b1}", json={"name": "Atakum Merkez", "city": "Samsun"})).status_code == 200
    assert (await cl.post(f"/v1/org/pages/{p1}/branch", json={"branch_id": b2})).status_code == 200
    v = (await cl.get("/v1/org/branches")).json()
    got = {b["name"]: sorted(p["id"] for p in b["pages"]) for b in v["branches"]}
    assert got == {"Atakum Merkez": [], "İlkadım": sorted([p1, p2])}
    assert (await cl.post(f"/v1/org/pages/{p1}/branch", json={"branch_id": None})).status_code == 200
    assert [p["id"] for p in (await cl.get("/v1/org/branches")).json()["unassigned"]] == [p1]

    # Kapat: sayfalari subesiz kalir, kayitlar yerinde
    assert (await cl.delete(f"/v1/org/branches/{b2}")).status_code == 200
    v = (await cl.get("/v1/org/branches")).json()
    assert [b["name"] for b in v["branches"]] == ["Atakum Merkez"] and {p["id"] for p in v["unassigned"]} == {p1, p2}
    assert (await cl.post(f"/v1/org/pages/{p2}/branch", json={"branch_id": b2})).status_code == 404
    assert _q("SELECT status FROM core.nodes WHERE id = %s", b2)[0][0] == "archived"
    page = (await cl.get(f"/v1/listings/{p2}")).json()["listing"]
    assert "branch" not in page["business"]

    # Kurumun olmayan sayfa subeye baglanamaz
    assert (await cl.post(f"/v1/org/pages/{other}/branch", json={"branch_id": b1})).status_code == 404


async def test_branches_need_org_member(client):
    """Baska bir hesap kurumun subelerini goremez, sube acamaz."""
    cl = client
    await _account(cl)
    oid = (await cl.post("/v1/orgs", json={"type": "limited", "name": "Bir Ltd"})).json()["org"]["id"]
    await cl.post(f"/v1/orgs/{oid}/act")
    b = (await cl.post("/v1/org/branches", json={"name": "Merkez"})).json()["id"]
    await _account(cl)
    cl.cookies.set("n3_as", oid)       # baskasinin kurumunu cerezle secmeye calisir
    assert (await cl.get("/v1/org/branches")).status_code == 409
    assert (await cl.delete(f"/v1/org/branches/{b}")).status_code == 409
    assert _q("SELECT status FROM core.nodes WHERE id = %s", b)[0][0] == "active"
