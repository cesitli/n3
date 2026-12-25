"""Sayfa gorselleri (086): dosya denetimi, ust verinin atilmasi, kimin gordugu, misafirin isiyle birlikte tasinmasi."""
import base64
import json
import uuid

import pytest

from app import images, seo
from app.agent import booking
from app.web import render_ssr
from tests.test_booking_db import SETUP
from tests.test_credit_db import client  # noqa: F401
from tests.test_flow_db import ADMIN
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_listing_fee_db import _q
from tests.test_page_fees_db import _attrs, _face, _save, _start, closed  # noqa: F401

needs_db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABQODxIPDRQSEBIXFRQYHjIhHhwcHj0sLiQySUBMS0dARkVQWnNiUFVtVkVGZIhlbXd7gYKBTmCNl4x9lnN+gXz/"
    "2wBDARUXFx4aHjshITt8U0ZTfHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHz/wAARCAAoACgDASIAAhEBAxEB/8QA"
    "FQABAQAAAAAAAAAAAAAAAAAAAAT/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFgEBAQEAAAAAAAAAAAAAAAAAAAIF/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/a"
    "AAwDAQACEQMRAD8AmAQ2gAAAAAAAAAAAAAAAH//Z")
EXIF = b"\xff\xe1" + (2 + 6 + 30).to_bytes(2, "big") + b"Exif\x00\x00" + b"GPS 41.29,36.33 iPhone".ljust(30)


# --- dosya denetimi (veritabani yok) ------------------------------------------------------------
def test_metadata_comments_and_trailing_data_are_dropped():
    said = JPEG[:2] + EXIF + b"\xff\xfe\x00\x08gizli!" + JPEG[2:] + b"<script>alert(1)</script>PK\x03\x04"
    out = images.clean_jpeg(said)
    assert out == images.clean_jpeg(JPEG) and out[:2] == b"\xff\xd8" and out[-2:] == b"\xff\xd9"
    for x in (b"GPS", b"Exif", b"gizli", b"script", b"PK"):
        assert x not in out
    assert images.clean_jpeg(out) == out


@pytest.mark.parametrize("bad", [b"", b"GIF89a" + b"0" * 200, b"\x89PNG\r\n\x1a\n" + b"0" * 200, b"\xff\xd8\xff\xd9", JPEG[:-40], JPEG[:60],
                                 b"<svg onload=alert(1)>", b"\xff\xd8" + b"0" * (images.MAX_BYTES + 1)])
def test_other_files_and_broken_ones_are_refused(bad):
    with pytest.raises(ValueError):
        images.clean_jpeg(bad)


def test_size_limits():
    at = JPEG.index(b"\xff\xc0") + 5
    for side in (8, 5000):
        with pytest.raises(ValueError):
            images.clean_jpeg(JPEG[:at] + side.to_bytes(2, "big") + JPEG[at + 2:])


def test_sensitive_role_page_has_no_images():
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    s = booking.Setup.model_validate({**SETUP, "logo": a, "services": [{**SETUP["services"][0], "photo": b}, *SETUP["services"][1:]]})
    row = {"role_name": "isletme", "role_label": "İşletme", "role_edge_id": uuid.uuid4(), "role_sensitive": False}
    open_ = booking._listing_attrs(s, row, None)
    assert open_["images"] == {"logo": a} and open_["offerings"][0]["photo"] == b
    shut = str(booking._listing_attrs(s, {**row, "role_sensitive": True}, None))
    assert a not in shut and b not in shut
    ch = booking.changes({**SETUP, "logo": a}, {**SETUP, "cover": b})
    assert [(c["op"], c["label"]) for c in ch] == [("-", "Logo"), ("+", "Kapak görseli")]
    for bad in ("https://evil.example/x.jpg", "../x", a.upper() + "'"):
        with pytest.raises(ValueError):
            booking.Setup.model_validate({**SETUP, "cover": bad})


def test_plain_page_shows_only_site_images():
    i = str(uuid.uuid4())
    html = render_ssr({"head": [{"type": "header", "id": "h", "text": "Ad", "cover": i}]})
    assert f'<img class="biz-cover" src="/gorsel/{i}.jpg" alt="">' in html
    html = render_ssr({"head": [{"type": "offerings", "id": "o", "items": [{"name": "Kesim", "photo": i, "photo_alt": '"><script>'}]}]})
    assert f'<img class="of-photo" src="/gorsel/{i}.jpg" alt="&quot;&gt;&lt;script&gt;" loading="lazy">Kesim' in html


# --- arama bilgisi: dosya adi, aciklama, yapilandirilmis veri (13.13) ---------------------------
def test_images_are_named_and_described_from_the_page():
    a, b, c = (str(uuid.uuid4()) for _ in range(3))
    biz = {"images": {"cover": a, "logo": b}, "place": {"city": "Samsun", "district": "İlkadım"}, "type_label": "Güzellik salonu",
           "offerings": [{"name": "Protez tırnak", "photo": c}, {"name": "Kalıcı oje", "photo": c}, {"name": "Bakım"}]}
    x = {"title": "Selin Nail Art", "url": "u", "business": biz}
    assert seo.photos(x) == [
        {"src": f"/gorsel/selin-nail-art-guzellik-salonu-ilkadim-samsun-{a}.jpg", "alt": "Selin Nail Art, Güzellik salonu, İlkadım/Samsun"},
        {"src": f"/gorsel/selin-nail-art-logo-{b}.jpg", "alt": "Selin Nail Art logosu"},
        {"src": f"/gorsel/protez-tirnak-selin-nail-art-ilkadim-samsun-{c}.jpg", "alt": "Protez tırnak, Selin Nail Art, İlkadım/Samsun"}]
    second = seo.offer_picture("Selin Nail Art", biz, biz["offerings"][1])       # ayni gorselin adresi tek, aciklamasi kalemin
    assert second["src"] == seo.photos(x)[2]["src"] and second["alt"].startswith("Kalıcı oje, ")
    ld = json.loads(seo.json_ld(x))
    assert ld["image"].endswith(f"-samsun-{a}.jpg") and ld["logo"].endswith(f"-logo-{b}.jpg")
    first, _, bare = (o["itemOffered"] for o in ld["makesOffer"])
    assert first["image"]["caption"] == "Protez tırnak, Selin Nail Art, İlkadım/Samsun" and "image" not in bare
    same = seo.pictures("Nail art", {"images": {"cover": a}, "type_label": "Nail art"})["cover"]
    assert same == {"src": f"/gorsel/nail-art-{a}.jpg", "alt": "Nail art"}        # tekrar yok


def test_image_address_is_found_by_its_id():
    i = str(uuid.uuid4())
    for name in (i, f"kuafor-{i}", f"protez-tirnak-samsun-{i}"):
        assert str(images.parse_name(name)) == i
    for bad in ("", "kuafor", f"-{i}", f"Kuafor-{i}", f"{i}-x", f"a--{i}", f"../{i}", i[:-1]):
        assert images.parse_name(bad) is None


# --- uctan uca ----------------------------------------------------------------------------------
async def _add(cl, iid, kind="cover", data=JPEG, mime="image/jpeg"):
    return await cl.post(f"/v1/jobs/{iid}/booking/image", params={"kind": kind}, content=data, headers={"content-type": mime})


@needs_db
async def test_image_is_private_until_published_and_closes_with_the_page(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    r = await _add(cl, iid, data=JPEG[:2] + EXIF + JPEG[2:])
    assert r.status_code == 200, r.text
    pic = r.json()
    assert (await _add(cl, iid)).json() == pic                                   # ayni gorsel ikinci kez saklanmaz
    item = (await _add(cl, iid, "item")).json()["id"]
    for data, mime, code in ((b"0" * 300, "image/jpeg", 422), (JPEG, "image/svg+xml", 415), (b"0" * (images.MAX_BYTES + 1), "image/jpeg", 413)):
        assert (await _add(cl, iid, data=data, mime=mime)).status_code == code
    assert (await _add(cl, iid, "baska")).status_code == 422
    r = await cl.get(pic["url"])
    assert r.status_code == 200 and b"GPS" not in r.content and r.headers["cache-control"] == "private, no-store"
    mine = dict(cl.cookies)
    cl.cookies.clear()
    assert (await cl.get(pic["url"])).status_code == 404                         # taslak: baskasi goremez
    for k, v in mine.items():
        cl.cookies.set(k, v)
    svc = [{**SETUP["services"][0], "photo": item}, *SETUP["services"][1:]]
    r = await _save(cl, iid, {**SETUP, "cover": pic["id"], "services": svc})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    x = await _face(cl, lid)
    head = {b["type"]: b for b in x["screen"]["head"]}
    assert head["header"]["cover"] == pic["id"] and head["offerings"]["items"][0]["photo"] == item
    cl.cookies.clear()
    r = await cl.get(pic["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers["x-content-type-options"] == "nosniff"
    page = (await cl.get("/" + x["url"].split("://", 1)[1].partition("/")[2])).text
    src, item_src = head["header"]["cover_src"], head["offerings"]["items"][0]["photo_src"]
    assert src != pic["url"] and src.endswith(f"-{pic['id']}.jpg") and page.count(src) >= 3   # onizleme, JSON-LD, sayfa
    assert pic["url"] not in page and page.count(item_src) >= 2 and f'alt="{head["offerings"]["items"][0]["photo_alt"]}"' in page
    assert f'property="og:image:alt" content="{head["header"]["cover_alt"]}"' in page
    named = await cl.get(src)
    assert named.status_code == 200 and named.content == r.content               # eski adres de, okunur adres de acilir
    assert (await cl.get(f"/gorsel/x-{uuid.uuid4()}.jpg")).status_code == (await cl.get("/gorsel/x.jpg")).status_code == 404
    smap = (await cl.get("/sitemap.xml")).text
    assert f"{src}</image:loc>" in smap and f"{item_src}</image:loc>" in smap
    for k, v in mine.items():
        cl.cookies.set(k, v)
    await cl.post(f"/v1/jobs/{iid}/booking/off", json={})
    cl.cookies.clear()
    assert (await cl.get(pic["url"])).status_code == 404                         # yayindan kalkti


@needs_db
async def test_someone_elses_image_does_not_enter_the_page(client):  # noqa: F811
    cl = client
    theirs = (await _add(cl, await _start(cl))).json()["id"]
    iid = await _start(cl)
    r = await _save(cl, iid, {**SETUP, "logo": theirs})
    assert r.status_code == 422 and "Görsel" in r.json()["detail"]
    assert (await _add(cl, str(uuid.uuid4()))).status_code == 404


@needs_db
async def test_image_follows_the_job_and_leaves_with_it(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    pic = (await _add(cl, iid)).json()["id"]
    to = _q("INSERT INTO core.nodes (kind, name, visibility, status, source) VALUES ('person', 'Hedef', 'private', 'active', 'user') RETURNING id")[0][0]
    _q("UPDATE core.nodes SET owner_id = id WHERE id = %s RETURNING id", to)
    me = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
    _q("SELECT core.merge_guest(%s, %s)", me, to)
    assert _q("SELECT owner_id FROM core.page_images WHERE id = %s", pic)[0][0] == to


@needs_db
async def test_unused_images_are_cleaned(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    old, used = (await _add(cl, iid, "logo")).json()["id"], (await _add(cl, iid, "cover")).json()["id"]
    lid = (await _save(cl, iid, {**SETUP, "cover": used})).json()["listing_id"]
    _q("UPDATE core.page_images SET created_at = now() - interval '2 days' WHERE intent_id = %s RETURNING id", iid)
    assert (await _add(cl, iid, "item")).status_code == 200
    kept = {str(x) for (x,) in _q("SELECT id FROM core.page_images WHERE intent_id = %s", iid)}
    assert used in kept and old not in kept and _attrs(lid)["images"] == {"cover": used}
