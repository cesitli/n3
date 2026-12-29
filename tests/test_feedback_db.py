"""Ekran goruntulu geri bildirim (128): gonderme, resim, kimin gordugu, sonuc, resmin suresi, misafirin hesaba gecmesi."""
import io
import uuid

import httpx
import psycopg
import pytest
from PIL import Image

from app import feedback
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture
async def client(_client):  # noqa: F811
    return _client


def _q(sql, *a):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else None


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (390, 844), (240, 240, 235)).save(out, "JPEG")
    return out.getvalue()


async def _send(cl, **kw):
    return await cl.post("/v1/feedback", json={"kinds": list(feedback.book()["kinds"])[:2], "page": "/", **kw})


async def test_feedback_reaches_the_admin_and_the_result_comes_back(client):
    from app.main import app
    cl = await _guest(client)
    v = (await cl.get("/v1/feedback")).json()
    assert v["kinds"] and v["mine"] == []
    assert (await cl.post("/v1/feedback", json={"kinds": ["olmayan"]})).status_code == 422
    assert (await cl.post("/v1/feedback", json={"kinds": []})).status_code == 422
    key = "A" * 43
    r = await _send(cl, note="Boyacı bekliyordum", page=f"/ie/{key}?x=1", width=390, height=844)
    assert r.status_code == 200, r.text
    fid = r.json()["id"]
    ctx = _q("SELECT context FROM core.feedback WHERE id = %s", fid)[0][0]
    assert key not in str(ctx) and "?" not in ctx["page"] and ctx["screen"] == "390x844"      # baglanti anahtari saklanmaz
    # resim: yalniz JPEG, bir kez
    jpg = {"Content-Type": "image/jpeg"}
    assert (await cl.post(f"/v1/feedback/{fid}/shot", content=b"x" * 500, headers=jpg)).status_code == 422
    assert (await cl.post(f"/v1/feedback/{fid}/shot", content=_jpeg(), headers=jpg)).status_code == 200
    assert (await cl.post(f"/v1/feedback/{fid}/shot", content=_jpeg(), headers=jpg)).status_code == 409
    assert (await cl.get(f"/v1/admin/feedback/{fid}/shot.jpg")).status_code == 403              # gonderen bile yonetim yolundan acamaz

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as other:
        await _guest(other)
        assert (await other.get("/v1/feedback")).json()["mine"] == []
        assert (await other.post(f"/v1/feedback/{fid}/shot", content=_jpeg(), headers=jpg)).status_code == 409
        end = {"result": next(iter(feedback.book()["results"])), "answer": "Artık boyacılar üstte."}
        assert (await other.post(f"/v1/admin/feedback/{fid}", json=end)).status_code == 403
        me = _q("SELECT owner_id FROM core.auth_tokens WHERE token_type = 'session' ORDER BY created_at DESC LIMIT 1")[0][0]
        _q("SELECT core.admin_grant(%s, '{trust}')", me)
        f = (await other.get("/v1/admin")).json()["feedback"]
        x = next(i for i in f["items"] if i["id"] == fid)
        assert x["note"] == "Boyacı bekliyordum" and x["shot"] and not x["member"] and f["results"]
        img = await other.get(f"/v1/admin/feedback/{fid}/shot.jpg")
        assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg" and "no-store" in img.headers["cache-control"]
        assert (await other.post(f"/v1/admin/feedback/{fid}", json={"result": "olmayan"})).status_code == 422
        assert (await other.post(f"/v1/admin/feedback/{fid}", json=end)).status_code == 200
        assert (await other.post(f"/v1/admin/feedback/{fid}", json=end)).status_code == 404

    m = (await cl.get("/v1/feedback")).json()["mine"][0]
    assert m["new"] and m["say"] and m["answer"] == "Artık boyacılar üstte."
    assert (await cl.post(f"/v1/feedback/{fid}/seen")).json()["ok"]
    assert not (await cl.get("/v1/feedback")).json()["mine"][0]["new"]


async def test_old_pictures_go_but_the_feedback_stays(client):
    cl = await _guest(client)
    ids = [(await _send(cl)).json()["id"] for _ in range(3)]
    for i in ids:
        await cl.post(f"/v1/feedback/{i}/shot", content=_jpeg(), headers={"Content-Type": "image/jpeg"})
    _q("UPDATE core.feedback SET result = 'x1', decided_at = now() - interval '31 days' WHERE id = %s", ids[0])
    _q("UPDATE core.feedback SET created_at = now() - interval '181 days' WHERE id = %s", ids[1])
    assert _q("SELECT core.feedback_shots_purge()")[0][0] >= 2
    left = dict(_q("SELECT id::text, shot IS NOT NULL FROM core.feedback WHERE id = ANY(%s::uuid[])", ids))
    assert left == {ids[0]: False, ids[1]: False, ids[2]: True}


async def test_daily_limit_and_guest_feedback_follows_the_account(client):
    cl = await _guest(client)
    fid = (await _send(cl)).json()["id"]
    me = _q("SELECT owner_id FROM core.feedback WHERE id = %s", fid)[0][0]
    _q("INSERT INTO core.feedback (owner_id, kinds) SELECT %s, '{x1}' FROM generate_series(1, 19)", me)
    assert (await _send(cl)).status_code == 429
    to = uuid.uuid4()
    with psycopg.connect(ADMIN) as c:      # birlestirmenin sonunda dugume yazilan isaret (008)
        c.execute("INSERT INTO core.nodes (id, owner_id, kind, name) VALUES (%s, %s, 'person', 'Hesap')", (to, to))
        c.execute("UPDATE core.nodes SET attributes = attributes || jsonb_build_object('merged_into', %s::text) WHERE id = %s", (str(to), me))
        assert c.execute("SELECT owner_id FROM core.feedback WHERE id = %s", (fid,)).fetchone()[0] == to
        c.rollback()
