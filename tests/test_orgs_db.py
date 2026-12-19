"""Tuzel kisilik ve "X adina calis" (039), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Kurum kendi verisinin sahibidir; kisi uyelikle baglanir; sahip, ortak ve yonetici kurum adina calisir,
calisan ve uye calisamaz. Yetki her istekte cekirdekte yeniden denetlenir; kimin yaptigi olaylara duser.
"""
import psycopg

from tests.test_auth_db import _account
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_phone_db import ADMIN, _guest, _intent
from tests.test_phone_db import client  # noqa: F401,F811
from tests.test_phone_db import pytestmark  # noqa: F401


def _q(sql: str, *args):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


def _jar(cl) -> dict:
    return {c.name: c.value for c in cl.cookies.jar}


def _use(cl, jar: dict) -> None:
    cl.cookies.clear()
    for k, v in jar.items():
        cl.cookies.set(k, v)


async def _person(cl) -> str:
    """Hesabin kisi dugumu (oturumdan)."""
    jobs = (await cl.get("/v1/jobs")).json()["jobs"]
    return str(_q("SELECT owner_id FROM core.intents WHERE id = %s", jobs[0]["intent_id"])[0][0])


async def test_org_lifecycle(client):
    cl = client
    # Misafir kurum kuramaz: once numara
    await _guest(cl)
    r = await cl.post("/v1/orgs", json={"type": "sahis_isletmesi", "name": "Deneme"})
    assert r.status_code == 403 and r.headers.get("X-N3-Need") == "phone"

    # A: dogrulanmis hesap; kurum turleri sozlukten
    await _account(cl)
    a_person = await _person(cl)
    x = (await cl.get("/v1/orgs")).json()
    tops = {t["key"]: t for t in x["types"]}
    assert set(tops) == {"isletme", "yari_kurum", "kurum"} and x["orgs"] == [] and x["acting"] is None
    assert {k["key"] for k in tops["yari_kurum"]["kinds"]} >= {"kooperatif", "dernek"}
    assert tops["kurum"]["approval"] is True
    assert (await cl.post("/v1/orgs", json={"type": "kisi", "name": "Olmaz"})).status_code == 422
    r = await cl.post("/v1/orgs", json={"type": "sahis_isletmesi", "name": "  Yılmaz   Kuaför "})
    assert r.status_code == 200, r.text
    org = r.json()["org"]
    assert org["name"] == "Yılmaz Kuaför" and org["role"] == "sahip" and org["act_as"] is True
    oid = org["id"]
    assert _q("SELECT owner_id::text, kind FROM core.nodes WHERE id = %s", oid)[0] == (oid, "org")

    # Kendi adina is: kisinin
    personal_job = await _intent(cl, "Evimi boyatmak istiyorum")

    # Adina calis: istekler kurumun kapsaminda; kisinin isi gorunmez, kurumun isi kuruma yazilir
    r = await cl.post(f"/v1/orgs/{oid}/act")
    assert r.status_code == 200, r.text
    me = (await cl.get("/v1/me")).json()
    assert me["acting"]["name"] == "Yılmaz Kuaför" and me["acting"]["role"] == "sahip"
    assert "profile" not in me and "account" not in me and "orgs" not in me
    assert me["screen"]["blocks"][0]["text"] == "Yılmaz Kuaför"
    j = (await cl.get("/v1/jobs")).json()
    assert j["acting"]["name"] == "Yılmaz Kuaför" and j["jobs"] == []
    org_job = await _intent(cl, "Dükkana klima taktırmak istiyorum")
    assert str(_q("SELECT owner_id FROM core.intents WHERE id = %s", org_job)[0][0]) == oid
    # kimin yaptigi: olaylara kisi duser
    actors = {str(a[0]) for a in _q("SELECT actor_node_id FROM core.events WHERE owner_id = %s AND actor_kind = 'user'", oid)}
    assert actors == {a_person}
    # Kisinin kendine ait uclari kurum adina calisirken de kisinindir
    assert (await cl.get("/v1/me/profile")).status_code == 200
    assert (await cl.get("/v1/orgs")).json()["acting"] == oid

    # Uye davet: ortak ve calisan
    inv = (await cl.post("/v1/org/members", json={"role": "ortak", "label": "Ali"})).json()
    emp = (await cl.post("/v1/org/members", json={"role": "calisan", "label": "Veli"})).json()
    acc = (await cl.post("/v1/org/members", json={"role": "muhasebeci", "label": "Muhasebe", "access_days": 30})).json()
    assert inv["url"].split("/kurum-davet/")[1] and emp["url"] != inv["url"]
    assert (await cl.post("/v1/org/members", json={"role": "patron", "label": "X"})).status_code == 422
    v = (await cl.get("/v1/org")).json()
    assert [m["status"] for m in v["members"]].count("invited") == 3
    assert {r["key"] for r in v["roles"]} >= {"sahip", "ortak", "calisan"}
    a_jar = _jar(cl)

    # B: ortak olarak katilir ve kurum adina calisir: ayni isleri gorur
    await _account(cl)
    tok = inv["url"].split("/kurum-davet/")[1]
    p = (await cl.post("/v1/orgs/invites/peek", json={"token": tok})).json()
    assert p["org"] == "Yılmaz Kuaför" and p["role_label"] == "Ortak"
    assert (await cl.post("/v1/orgs/invites/accept", json={"token": tok})).status_code == 200
    assert (await cl.post("/v1/orgs/invites/accept", json={"token": tok})).status_code == 404   # tek kullanimlik
    assert (await cl.post(f"/v1/orgs/{oid}/act")).status_code == 200
    jobs = (await cl.get("/v1/jobs")).json()["jobs"]
    assert [x["intent_id"] for x in jobs] == [org_job] and personal_job not in str(jobs)
    v = (await cl.get("/v1/org")).json()
    sahip = next(m for m in v["members"] if m["role"] == "sahip")
    assert sahip["can_revoke"] is False
    assert (await cl.delete(f"/v1/org/members/{sahip['id']}")).status_code == 403     # ortak sahibi cikaramaz
    assert not any(r["key"] == "sahip" for r in v["roles"])                           # ortak sahip davet edemez
    b_jar = _jar(cl)

    # C: calisan olarak katilir; kurum adina calisamaz, cerez olsa da kendi hesabinda kalir
    await _account(cl)
    assert (await cl.post("/v1/orgs/invites/accept", json={"token": emp["url"].split("/kurum-davet/")[1]})).status_code == 200
    mine = (await cl.get("/v1/orgs")).json()["orgs"]
    assert mine[0]["role"] == "calisan" and mine[0]["act_as"] is False
    assert (await cl.post(f"/v1/orgs/{oid}/act")).status_code == 403
    cl.cookies.set("n3_as", oid)
    assert org_job not in str((await cl.get("/v1/jobs")).json())
    assert (await cl.get("/v1/org")).status_code == 409

    # A: ortagi cikarir; B'nin cerezi artik ise yaramaz (yetki her istekte denetlenir)
    _use(cl, a_jar)
    v = (await cl.get("/v1/org")).json()
    b_row = next(m for m in v["members"] if m["role"] == "ortak")
    assert b_row["can_revoke"] is True
    assert (await cl.delete(f"/v1/org/members/{b_row['id']}")).status_code == 200
    _use(cl, b_jar)
    j = (await cl.get("/v1/jobs")).json()
    assert "acting" not in j and org_job not in str(j)

    # A: son sahip ayrilamaz; kendi hesabina doner
    _use(cl, a_jar)
    assert (await cl.post("/v1/orgs/self")).status_code == 200
    cl.cookies.delete("n3_as")
    assert (await cl.post(f"/v1/orgs/{oid}/leave")).status_code == 409
    jobs = (await cl.get("/v1/jobs")).json()["jobs"]
    assert personal_job in str(jobs) and org_job not in str(jobs)
    # Onay isteyen tur (belediye): onaylanana kadar adina calisilamaz
    r = (await cl.post("/v1/orgs", json={"type": "belediye", "name": "Deneme Belediyesi"})).json()
    assert r["org"]["pending"] is True and r["org"]["act_as"] is False
    assert (await cl.post(f"/v1/orgs/{r['org']['id']}/act")).status_code == 403
    me = (await cl.get("/v1/me")).json()
    assert {o["name"] for o in me["orgs"]["list"]} == {"Yılmaz Kuaför", "Deneme Belediyesi"}
    assert any(b["type"] == "orgs" for b in me["screen"]["blocks"])


async def test_app_cannot_read_other_org_members(client):
    """Uyelik tablosu RLS altinda: kisi yalniz kendi uyeligini, kurum yalniz kendi uyelerini gorur."""
    from app.db.pool import owner_tx

    cl = client
    await _account(cl)
    oid = (await cl.post("/v1/orgs", json={"type": "dernek", "name": "Atakum Doğa Derneği"})).json()["org"]["id"]
    owner = await _person(cl)
    await _account(cl)
    other = await _person(cl)
    async with owner_tx(other) as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM core.org_members WHERE org_id = %s", (oid,))
        assert (await cur.fetchone())["n"] == 0
        cur = await conn.execute("SELECT core.org_can_act(%s) AS r", (oid,))
        assert (await cur.fetchone())["r"] is None
    async with owner_tx(owner) as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM core.org_members WHERE org_id = %s", (oid,))
        assert (await cur.fetchone())["n"] == 1
