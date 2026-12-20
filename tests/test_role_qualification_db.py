"""Rol ↔ resmi belge (MYK yeterlilikleri; 049 qualification, 050), gercek PostgreSQL 18 uzerinde.

Kural onerir (rol adindan sozluk benzerligi, model yok), kullanici secer; bu bir beyandir, belge numarasi
istenmez. Yalniz kendi, hassas olmayan rolune; en cok 10; sozlukte etkin olmayan anahtar kabul edilmez.
"""
import psycopg
import pytest

from tests.test_flow_db import (  # noqa: F401  (fikstur ve atlama kurali)
    _guest,
    client,
    pytestmark,
)
from tests.test_role_occupation_db import _last_owner, _q, _roles


def _have_myk() -> bool:
    if not _q("SELECT to_regprocedure('core.role_set_qualifications(text, text[])')")[0][0]:
        return False
    return _q("SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND kind = 'qualification' AND status = 'active'"
              " AND source = 'myk_yeterlilik'")[0][0] > 100


async def test_user_declares_qualifications_for_own_role(client):  # noqa: F811
    if not _have_myk():
        pytest.skip("050 ya da MYK tohumu yuklu degil")
    cl = await _guest(client)
    owner = _last_owner()
    await _roles(owner, "Aşçı")
    await _roles(owner, "Meclis üyeliği", sensitive=True)

    r = await cl.get("/v1/roles/asci/qualifications")
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["qualifications"] == [] and c["max"] == 10
    sug = c["suggestions"]
    assert sug and sug[0]["label"] == "Aşçı" and sug[0]["key"].startswith("myk_")
    assert len(c["sectors"]) > 5 and all(s["n"] > 0 for s in c["sectors"])
    sec = sug[0]["sector"]
    x = (await cl.get("/v1/roles/asci/qualifications", params={"sector": sec})).json()
    assert x["sector"] == sec and sug[0]["key"] in {i["key"] for i in x["items"]}

    # Oneri kendiliginden yazilmaz; kullanici secer
    me = (await cl.get("/v1/me")).json()
    assert next(r for r in me["roles"] if r["key"] == "asci")["qualifications"] == []
    keys = [s["key"] for s in sug[:2]]
    r = await cl.post("/v1/roles/asci/qualifications", json={"keys": keys + keys[:1]})   # tekrar tek sayilir
    assert r.status_code == 200, r.text
    assert sorted(q["key"] for q in r.json()["qualifications"]) == sorted(keys)
    me = (await cl.get("/v1/me")).json()
    assert {q["key"] for q in next(r for r in me["roles"] if r["key"] == "asci")["qualifications"]} == set(keys)

    # Gecersiz secimler
    assert (await cl.post("/v1/roles/asci/qualifications", json={"keys": ["myk_yok_boyle"]})).status_code == 404
    assert (await cl.post("/v1/roles/asci/qualifications", json={"keys": ["Myk 1"]})).status_code == 422
    assert (await cl.post("/v1/roles/asci/qualifications", json={"keys": [f"myk_{i}" for i in range(11)]})).status_code == 422
    assert (await cl.post("/v1/roles/yok_boyle/qualifications", json={"keys": keys})).status_code == 404
    assert (await cl.post("/v1/roles/meclis_uyeligi/qualifications", json={"keys": keys})).status_code == 422
    assert (await cl.get("/v1/roles/meclis_uyeligi/qualifications")).status_code == 422

    # Kaldirma; olaylar
    assert (await cl.post("/v1/roles/asci/qualifications", json={"keys": []})).status_code == 200
    me = (await cl.get("/v1/me")).json()
    assert next(r for r in me["roles"] if r["key"] == "asci")["qualifications"] == []
    ev = _q("SELECT payload FROM core.events WHERE owner_id = %s AND kind = 'role_qualifications_set' ORDER BY created_at",
            owner)
    assert len(ev) == 2

    # Baskasi benim rolume belge yazamaz (RLS)
    from app.db.pool import owner_tx

    client.cookies.clear()
    await _guest(client)
    other = _last_owner()
    assert other != owner
    with pytest.raises(psycopg.errors.NoDataFound):
        async with owner_tx(other) as conn:
            await conn.execute("SELECT core.role_set_qualifications('asci', %s)", (keys,))
