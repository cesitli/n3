"""Ilan ve talep resimleri (093): ekleme, siralama, silme, kimin gordugu, ust verinin atilmasi, ilan sayfasi."""
import io
import uuid

import pytest
from PIL import Image

from app import images
from app.agent import intents, jobs, match, photos
from app.screens.compose import listing_screen
from app.web import render_ssr
from tests.test_edit_db import ANSWERS, _cons, _job, _node
from tests.test_flow_db import ADMIN, client  # noqa: F401
from tests.test_listing_fee_db import _q
from tests.test_page_images_db import EXIF

needs_db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _jpeg(n: int = 0, side: int = 64, **kw) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (side, side), (n * 25 % 256, 90, 140)).save(out, "JPEG", **kw)
    return out.getvalue()


def _with_gps() -> bytes:
    """Telefonun yazdigi bicimde: GPS etiketleri, cihaz ve tarih EXIF'te."""
    x = Image.Exif()
    x[0x010F], x[0x0110], x[0x0132] = "Telefoncu", "Model X", "2026:12:22 10:00:00"
    x.get_ifd(0x8825).update({1: "N", 2: (41.0, 17.0, 12.0), 3: "E", 4: (36.0, 20.0, 1.0)})
    return _jpeg(7, exif=x.tobytes())


def _exif(data: bytes) -> dict:
    x = Image.open(io.BytesIO(data)).getexif()
    return {**x, **x.get_ifd(0x8825)}


# --- veritabani yok -----------------------------------------------------------------------------
def test_gps_and_device_are_removed_from_a_real_photo():
    raw = _with_gps()
    assert _exif(raw)[2] == (41.0, 17.0, 12.0)      # girdi gercekten konum tasiyor
    out = images.clean_jpeg(raw)
    assert not _exif(out) and b"Telefoncu" not in out and b"Exif" not in out
    assert Image.open(io.BytesIO(out)).size == (64, 64)


def _face(**kw) -> dict:
    return {"title": "Satılık bisiklet", "side": "supply", "fields": [], "scene": str(uuid.uuid4()), **kw}


def test_photos_replace_the_scene_on_the_listing():
    ids = [str(uuid.uuid4()) for _ in range(3)]
    head = {b["type"]: b for b in listing_screen(_face(photos=ids))["head"]}
    assert head["photos"]["items"] == ids and "scene" not in head["header"] and head["header"]["sign"]
    plain = {b["type"]: b for b in listing_screen(_face())["head"]}
    assert "photos" not in plain and plain["header"]["scene"]
    html = render_ssr(listing_screen(_face(photos=ids, title='A "b" <i>')))
    assert html.count('class="ilan-foto"') == 3 and f'src="/gorsel/{ids[0]}.jpg"' in html and "<i>" not in html
    assert "photos" not in {b["type"] for b in listing_screen(_face(photos=["../x"]))["head"]}   # gecersiz kimlik ekrana girmez


def test_photo_answer_is_not_a_line_in_the_summary():
    a = [{"id": "foto", "label": "Fotoğraf", "value": "2 fotoğraf", "shared": False, "type": "photo_upload"}, ANSWERS[0]]
    assert [x["id"] for x in intents._summary(a)] == ["oda"]
    assert [x["label"] for x in jobs._known({"answers": a})] == ["Kaç oda?"]


def test_terms_say_that_photos_are_visible():
    assert any("resim" in t for t in match.TERMS) and match.TERMS_VERSION == "g4"


# --- uctan uca ----------------------------------------------------------------------------------
async def _add(cl, iid, data=None, mime="image/jpeg"):
    return await cl.post(f"/v1/jobs/{iid}/photos", content=_jpeg() if data is None else data, headers={"content-type": mime})


async def _ok(cl, iid, n: int) -> list[str]:
    r = await _add(cl, iid, _jpeg(n))
    assert r.status_code == 200, r.text
    return r.json()["photos"]


@pytest.fixture
def out(client):  # noqa: F811
    """Oturumsuz ziyaretci gibi istek."""
    async def get(url):
        mine = dict(client.cookies)
        client.cookies.clear()
        try:
            return await client.get(url)
        finally:
            for k, v in mine.items():
                client.cookies.set(k, v)
    return get


@needs_db
async def test_photo_is_private_until_published_and_closes_with_the_listing(client, out):  # noqa: F811
    cl = client
    iid, _ = await _job(cl, listed=False)
    r = await _add(cl, iid, _with_gps())
    assert r.status_code == 200 and r.json()["live"] is False, r.text
    url = images.path(r.json()["photos"][0])
    mine = await cl.get(url)
    assert mine.status_code == 200 and mine.headers["cache-control"] == "private, no-store"
    assert not _exif(mine.content) and b"Telefoncu" not in mine.content
    assert not _q("SELECT id FROM core.page_images WHERE intent_id = %s AND position('Telefoncu'::bytea IN body) > 0", iid)
    assert (await out(url)).status_code == 404                                   # yayinlanmadi
    v = (await cl.get(f"/v1/jobs/{iid}/match")).json()["visibility"]
    assert [images.path(p) for p in v["preview"]["photos"]] == [url]             # onaydan once gorunur
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = _cons(iid)["listing_id"]
    assert (await out(url)).status_code == 200
    x = (await out(f"/v1/listings/{lid}")).json()["listing"]
    assert [images.path(p) for p in x["photos"]] == [url] and "photos" in {b["type"] for b in x["screen"]["head"]}
    assert url in (await out((await out(f"/is/{lid}")).headers["location"])).text   # okunur adrese yonlenir (13.13)
    _q("UPDATE core.nodes SET attributes = attributes || jsonb_build_object('expires_at', now() - interval '1 minute') WHERE id = %s RETURNING id", lid)
    assert (await out(url)).status_code == 404                                   # suresi doldu
    _q("UPDATE core.nodes SET attributes = attributes || jsonb_build_object('expires_at', now() + interval '1 day') WHERE id = %s RETURNING id", lid)
    assert (await out(url)).status_code == 200
    await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": False})
    assert (await out(url)).status_code == 404 and (await cl.get(url)).status_code == 200


@needs_db
async def test_live_listing_follows_add_reorder_and_remove(client, out):  # noqa: F811
    cl = client
    iid, lid = await _job(cl)
    before = _node(lid)
    await _ok(cl, iid, 1)
    await _ok(cl, iid, 2)
    a, b, c = await _ok(cl, iid, 3)
    assert _node(lid)["photos"] == [a, b, c] and (await _ok(cl, iid, 2)) == [a, b, c]     # ayni dosya ikinci kez eklenmez
    r = await cl.put(f"/v1/jobs/{iid}/photos", json={"ids": [c, a]})
    assert r.json() == {"photos": [c, a], "live": True}
    after = _node(lid)
    assert after["photos"] == [c, a] and after["fields"] == before["fields"] and after["expires_at"] == before["expires_at"]
    assert (await cl.get(images.path(b))).status_code == 404                     # kaldirilan silindi, sahibine de kapali
    assert (await cl.put(f"/v1/jobs/{iid}/photos", json={"ids": [a, b]})).status_code == 409
    assert _node(lid)["photos"] == [c, a]
    assert (await cl.put(f"/v1/jobs/{iid}/photos", json={"ids": []})).json()["photos"] == []
    assert "photos" not in _node(lid) and (await out(images.path(a))).status_code == 404


@needs_db
async def test_limits_and_bad_files(client):  # noqa: F811
    cl = client
    iid, _ = await _job(cl)
    for data, mime, code in ((b"0" * 300, "image/jpeg", 422), (_jpeg(), "image/svg+xml", 415),
                             (_jpeg(side=1700), "image/jpeg", 422), (b"0" * (images.MAX_BYTES + 1), "image/jpeg", 413)):
        assert (await _add(cl, iid, data, mime)).status_code == code
    for n in range(photos.MAX_PHOTOS):
        await _ok(cl, iid, n)
    r = await _add(cl, iid, _jpeg(9, side=48))
    assert r.status_code == 409 and "8 resim" in r.json()["detail"]


@needs_db
async def test_only_the_owner_adds_and_removes(client):  # noqa: F811
    cl = client
    iid, lid = await _job(cl)
    pic = (await _ok(cl, iid, 1))[0]
    cl.cookies.clear()
    other, _ = await _job(cl)
    assert (await _add(cl, iid)).status_code == 404
    assert (await cl.get(f"/v1/jobs/{iid}/photos")).status_code == 404
    assert (await cl.put(f"/v1/jobs/{iid}/photos", json={"ids": []})).status_code == 404
    assert (await cl.put(f"/v1/jobs/{other}/photos", json={"ids": [pic]})).status_code == 409   # baskasinin resmi alinmaz
    assert _node(lid)["photos"] == [pic]


@needs_db
async def test_sensitive_job_takes_no_photo(client):  # noqa: F811
    cl = client
    iid, _ = await _job(cl, listed=False)
    _q("UPDATE core.intents SET constraints = constraints || '{\"sensitive_flag\": true}' WHERE id = %s RETURNING id", iid)
    r = await _add(cl, iid, _jpeg()[:2] + EXIF + _jpeg()[2:])
    assert r.status_code == 409 and "özel nitelikli" in r.json()["detail"]
    assert (await cl.get(f"/v1/jobs/{iid}/photos")).json()["blocked"]


@needs_db
async def test_photo_leaves_with_the_record_and_pending_payment_carries_it(client):  # noqa: F811
    cl = client
    iid, _ = await _job(cl, listed=False)
    _q("UPDATE core.intents SET constraints = constraints || '{\"on_payment\": {\"name\": \"x\", \"attributes\": {}}}' WHERE id = %s RETURNING id", iid)
    pic = (await _ok(cl, iid, 1))[0]
    assert _cons(iid)["on_payment"]["attributes"]["photos"] == [pic]             # odeme gelince resimle yayinlanir
    assert (await cl.post(f"/v1/jobs/{iid}/erase", json={})).json()["kept"]      # sohbet silinir, is ve resmi durur
    assert _q("SELECT id FROM core.page_images WHERE id = %s", pic)
    assert (await cl.post(f"/v1/jobs/{iid}/close", json={})).status_code == 200
    r = await cl.post(f"/v1/jobs/{iid}/erase-record", json={})
    assert r.status_code == 200, r.text
    assert not _q("SELECT id FROM core.page_images WHERE id = %s", pic)
