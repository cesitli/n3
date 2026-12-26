"""Urun ilani uctan uca (13.16): ad ve fiyat yayin adiminda, yayindaki ilan urun duzeninde. N3_TEST_ADMIN_URL gerekir."""
import json

import psycopg
import pytest

from tests.test_edit_db import _cons, _job, _node
from tests.test_flow_db import ADMIN, client  # noqa: F401
from tests.test_listing_text_db import _a, _t, _view

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")

WHO = {"type": "single_select", "id": "cinsiyet", "label": "Kimin için", "options": [{"id": "k", "label": "Kadın"}, {"id": "e", "label": "Erkek"}]}
SIZE = {"type": "multi_select", "id": "beden", "label": "Beden", "options": [{"id": "s", "label": "S"}, {"id": "m", "label": "M"}]}


async def _clothes(cl, type_key="giyim", obj="giyim") -> str:
    iid, _ = await _job(cl, [_a(WHO, "Kadın", "k"), _a(SIZE, "S, M", ["s", "m"])], phase="pick_providers", listed=False)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET kind = 'sell_asset', constraints = constraints || %s::jsonb WHERE id = %s", (json.dumps(
            {"type": type_key, "matrix": {"object": obj, "action": "satmak"}, "facts": {},
             "place": {"city": "Samsun", "district": "Atakum", "by": "user"}}), iid))
    return iid


async def _p(cl, iid: str, status: int = 200, **body) -> dict:
    r = await cl.post(f"/v1/jobs/{iid}/product", json=body)
    assert r.status_code == status, r.text
    return r.json()


async def test_name_price_and_public_page(client):  # noqa: F811
    iid = await _clothes(client)
    v = await _view(client, iid)
    assert v["preview"]["title"] == "Kadın giyim" and "Tişört" in v["product"]["nouns"] and v["product"]["price"]["amount"] is None

    await _p(client, iid, 409, noun="Uçak")
    await _p(client, iid, 422, own="Ara 0532 111 22 33")
    await _p(client, iid, 422, price=-5)
    await _p(client, iid, 422)
    r = await _p(client, iid, noun="Tişört")
    assert r["preview"]["title"] == "Kadın tişört" and r["product"]["nouns"] == []
    r = await _p(client, iid, price=450)
    assert r["preview"]["product"]["price"]["amount"] == 450

    assert (await client.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})).status_code == 200
    lid = _cons(iid)["listing_id"]
    await _p(client, iid, price=400)                                     # yayindaki ilan da degisir
    assert _node(lid)["product"]["price"]["amount"] == 400
    scr = (await client.get(f"/v1/listings/{lid}")).json()["listing"]["screen"]
    head = {b["type"]: b for b in [*scr["head"], *scr["blocks"]]}
    assert "header" not in head and head["product"]["text"] == "Kadın tişört" and head["product"]["options"][0]["values"] == ["S", "M"]
    assert "Beden" not in [x["k"] for x in head["details"]["rows"]]


async def test_renaming_rewrites_the_draft_text(client):  # noqa: F811
    iid = await _clothes(client)
    await _t(client, iid, op="suggest")
    r = await _p(client, iid, noun="Elbise")
    assert r["text"]["want"]
    t = await _t(client, iid, op="suggest")
    assert "giyim" not in (t["text"] or "").lower() and not t["want"]


async def test_other_types_have_no_product_step(client):  # noqa: F811
    iid = await _clothes(client, "konut", "daire")
    v = await _view(client, iid)
    assert v["product"] is None and "product" not in v["preview"]
    await _p(client, iid, 409, price=100)


async def test_place_and_old_drafts(client):  # noqa: F811
    iid = await _clothes(client)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET constraints = constraints - 'place' WHERE id = %s", (iid,))
    v = await _view(client, iid)
    assert v["text"]["search"]["place"] is None
    t = await _t(client, iid, op="suggest")
    first = t["gaps"][0]["id"]
    n = await _t(client, iid, op="answer", field=first)
    assert len(n["gaps"]) == len(t["gaps"]) == 3 and first not in [g["id"] for g in n["gaps"]]     # siradaki tanimli soru gelir
    await _t(client, iid, 422, op="place", city="Atlantis")
    t = await _t(client, iid, op="place", city="Samsun", district="Atakum")
    assert t["search"]["place"] == {"city": "Samsun", "district": "Atakum"} and "Samsun" in t["search"]["title"] and t["want"]
    assert "Atakum" in (await _t(client, iid, op="suggest"))["text"]
    # eski kuralla yazilmis, onaylanmamis oneri kendiliginden yenilenir
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET constraints = jsonb_set(constraints, '{text,v}', '\"listing_text/v1\"') WHERE id = %s", (iid,))
    assert (await _view(client, iid))["text"]["want"]
