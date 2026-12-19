"""Rol ↔ meslek kolu (037), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Kural onerir (rol adindan sozluk benzerligi, model yok), kullanici secer; bag yalniz kendi rolune kurulur.
"""
import psycopg
import pytest

from tests.test_flow_db import (  # noqa: F401  (fikstur ve atlama kurali)
    ADMIN,
    _guest,
    client,
    pytestmark,
)


def _q(sql: str, *args):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


def _last_owner() -> str:
    return _q("SELECT id FROM core.nodes WHERE owner_id = id ORDER BY created_at DESC LIMIT 1")[0][0]


async def _roles(owner, *labels, sensitive=False):
    from app.agent.roles import resolve_role
    from app.db.pool import owner_tx

    async with owner_tx(owner) as conn:
        for label in labels:
            await resolve_role(conn, owner, label, personal_edge=None, sensitive=sensitive, status="active")


def test_suggestions_come_from_the_dictionary():
    def keys(text):
        return [r[0] for r in _q("SELECT key FROM core.occupation_suggest(%s, 5)", text)]

    assert keys("Kuaför")[:2] == ["esnaf_g09", "esnaf_g05"]       # ad + NACE tanimi (kuafor ve berber)
    assert keys("Berber")[0] == "esnaf_g05"
    assert keys("Fırıncı")[0] == "esnaf_d12"                       # Fırıncılık: ek atilir, harf katlanir
    assert {"esnaf_c08", "esnaf_k14"} <= set(keys("Tesisatçı"))
    assert keys("Ev sahibi") == [] and keys("Meclis üyesi") == [] and keys("") == []
    assert len(keys("Boyacı")) == 5                                # en cok p_limit


async def test_user_picks_occupation_for_own_role(client):
    cl = await _guest(client)
    owner = _last_owner()
    await _roles(owner, "Kuaför")
    await _roles(owner, "Meclis üyeliği", sensitive=True)

    r = await cl.get("/v1/roles/kuafor/occupations")
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["occupation"] is None and c["label"] == "Kuaför"
    assert [s["key"] for s in c["suggestions"]][:2] == ["esnaf_g09", "esnaf_g05"]
    assert len(c["sectors"]) == 11 and c["sectors"][0]["key"] == "esnaf_a"
    x = (await cl.get("/v1/roles/kuafor/occupations", params={"sector": "esnaf_g"})).json()
    assert "esnaf_g05" in {o["key"] for o in x["occupations"]}
    assert (await cl.get("/v1/roles/kuafor/occupations", params={"sector": "X'"})).status_code == 422

    # Oneri kendiliginden yazilmaz; kullanici secer
    me = (await cl.get("/v1/me")).json()
    k = next(r for r in me["roles"] if r["key"] == "kuafor")
    assert k["occupation"] is None and k["can_occupation"] is True
    r = await cl.post("/v1/roles/kuafor/occupation", json={"occupation": "esnaf_g05"})
    assert r.status_code == 200, r.text
    assert r.json()["occupation"]["label"] == "Erkek berberliği"
    me = (await cl.get("/v1/me")).json()
    k = next(r for r in me["roles"] if r["key"] == "kuafor")
    assert k["occupation"]["key"] == "esnaf_g05" and k["occupation"]["sector_key"] == "esnaf_g"

    # Gecersiz secimler
    assert (await cl.post("/v1/roles/kuafor/occupation", json={"occupation": "esnaf_zz99"})).status_code == 404
    assert (await cl.post("/v1/roles/kuafor/occupation", json={"occupation": "Esnaf G05"})).status_code == 422
    assert (await cl.post("/v1/roles/yok_boyle/occupation", json={"occupation": "esnaf_g05"})).status_code == 404
    # Hassas rol (yalniz baglantiyla acilan) meslek koluna baglanmaz
    m = next(r for r in me["roles"] if r["key"] == "meclis_uyeligi")
    assert m["can_occupation"] is False
    assert (await cl.post("/v1/roles/meclis_uyeligi/occupation", json={"occupation": "esnaf_g05"})).status_code == 422
    assert (await cl.get("/v1/roles/meclis_uyeligi/occupations")).status_code == 422

    # Kaldirma
    assert (await cl.post("/v1/roles/kuafor/occupation", json={"occupation": None})).status_code == 200
    me = (await cl.get("/v1/me")).json()
    assert next(r for r in me["roles"] if r["key"] == "kuafor")["occupation"] is None
    ev = _q("SELECT payload FROM core.events WHERE owner_id = %s AND kind = 'role_occupation_set' ORDER BY created_at",
            owner)
    assert [e[0]["occupation"] for e in ev] == ["esnaf_g05", None]


async def test_context_and_isolation(client):
    from app.agent.roles import role_context, user_roles
    from app.db.pool import owner_tx

    await _guest(client)
    owner = _last_owner()
    await _roles(owner, "Fırıncı")
    async with owner_tx(owner) as conn:
        await conn.execute("SELECT core.role_set_occupation('firinci', 'esnaf_d12')")
        role = next(r for r in await user_roles(conn, owner) if r["name"] == "firinci")
    # 029 gereksinim setleri icin baglam: rol, meslek kolu, sektor
    assert role_context(role) == {"role": "firinci", "occupation": "esnaf_d12", "sector": "esnaf_d"}

    # Baskasi benim rolume meslek kolu yazamaz (RLS)
    client.cookies.clear()
    await _guest(client)
    other = _last_owner()
    assert other != owner
    with pytest.raises(psycopg.errors.NoDataFound):
        async with owner_tx(other) as conn:
            await conn.execute("SELECT core.role_set_occupation('firinci', 'esnaf_d20')")
    assert _q("SELECT attributes ->> 'occupation' FROM core.nodes WHERE owner_id = %s AND kind = 'role' "
              "AND name = 'firinci'", owner)[0][0] == "esnaf_d12"
