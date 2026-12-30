"""Ilan ve talepler arama motorlarinda tek tek (Anayasa 13.13 v1.25): yalniz arama maddeli sartlarla (g3)
yayinlananlar; eski kayit kendiliginden acilmaz; turu kapali olan hic; suresi biten giris sayfasina yonlenir."""
import json

import psycopg
import pytest

from app import seo
from app.agent import match
from tests.test_edit_db import _cons, _job, _node
from tests.test_flow_db import ADMIN, client  # noqa: F401
from tests.test_listing_photos_db import _jpeg, out  # noqa: F401

needs_db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _attrs(**kw) -> dict:
    return {"kind": "get_service", "side": "demand", "search_terms": "g3", "type": "boya",
            "area": {"city": "Sinop", "district": "Gerze"}, **kw}


def test_only_listings_under_search_terms_and_open_types_are_indexable():
    assert seo.indexable(_attrs())
    assert not seo.indexable(_attrs(search_terms=None))            # arama maddesinden once yayinlanmis
    assert not seo.indexable(_attrs(type="muhtar"))                 # turu aramaya kapali (never)
    assert not seo.indexable(_attrs(unlisted=True))
    assert not seo.indexable(_attrs(search=False))                  # sahibi kapatti
    assert seo.path_for("01a28853-3886-74a9-9ee9-4389bb612fc9", "Ev boyası", _attrs()).startswith("/is/ev-boyasi-gerze-sinop-")
    assert seo.path_for("01a28853-3886-74a9-9ee9-4389bb612fc9", "Ev boyası", _attrs(search_terms=None)) == \
        "/is/01a28853-3886-74a9-9ee9-4389bb612fc9"


def test_terms_say_search_engines_and_what_stays_hidden():
    t = " ".join(match.TERMS)
    assert match.TERMS_VERSION == "g4" and "arama motorlarında" in t and "telefonun" in t


def test_listing_text_and_data_carry_no_identity_and_no_invented_price():
    x = {"title": "ev boyası", "side": "demand", "type": "boya", "area": {"city": "Sinop", "district": "Gerze"},
         "url": "https://test/is/x", "fields": [{"label": "Kaç oda?", "value": "2 oda"}], "photos": ["a" * 32]}
    assert seo.listing_title(x) == "Ev boyası – Talep · boyacı, Gerze/Sinop"
    assert "Kaç oda?: 2 oda" in seo.listing_description(x)
    d = json.loads(seo.listing_json_ld(x))
    assert d["@type"] == "Demand" and d["areaServed"]["name"] == "Gerze, Sinop" and "price" not in json.dumps(d)
    assert d["itemOffered"]["image"][0].endswith(f"/gorsel/{'a' * 32}.jpg")


def _set(iid: str, extra: dict) -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET constraints = constraints || %s::jsonb WHERE id = %s", (json.dumps(extra), iid))


@needs_db
async def test_new_listing_is_indexed_with_photo_and_old_one_is_not(client, out):  # noqa: F811
    cl = client
    iid, _ = await _job(cl, listed=False)
    _set(iid, {"type": "boya", "place": {"city": "Sinop", "district": "Gerze", "by": "user"}})
    r = await cl.post(f"/v1/jobs/{iid}/photos", content=_jpeg(3), headers={"content-type": "image/jpeg"})
    assert r.status_code == 200, r.text
    pic = r.json()["photos"][0]
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = _cons(iid)["listing_id"]
    a = _node(lid)
    assert a["search_terms"] == "g4" and a["area"] == {"city": "Sinop", "district": "Gerze"}

    old = await out(f"/is/{lid}")
    assert old.status_code == 301 and "-gerze-sinop-" in old.headers["location"]
    page = await out(old.headers["location"])
    assert page.status_code == 200 and '<meta name="robots" content="index, follow">' in page.text
    assert '"@type": "Demand"' in page.text and f"/gorsel/{pic}.jpg" in page.text
    assert 'property="og:image"' in page.text and 'href="/sinop/gerze/boya"' in page.text
    smap = (await out("/sitemap.xml")).text
    assert old.headers["location"] in smap and f"/gorsel/{pic}.jpg</image:loc>" in smap and "/sinop/gerze/boya<" in smap
    landing = await out("/sinop/gerze/boya")
    assert '<meta name="robots" content="index, follow">' in landing.text and old.headers["location"] in landing.text

    # bilgisi degisen kayit damgasini korur; arama maddesinden once yayinlanmis kayit duzenlenince de acilmaz
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.nodes SET attributes = attributes - 'search_terms' WHERE id = %s", (lid,))
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200 and "search_terms" not in _node(lid)
    unl = await out(f"/is/{lid}")
    assert unl.status_code == 200 and '<meta name="robots" content="noindex">' in unl.text and "Demand" not in unl.text

    # suresi biten aramaya acik kayit: arama trafigi turunun ve yerinin giris sayfasina
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.nodes SET attributes = attributes || jsonb_build_object('search_terms', 'g3',
                       'expires_at', now() - interval '1 minute') WHERE id = %s""", (lid,))
    gone = await out(f"/is/{lid}")
    assert gone.status_code == 301 and gone.headers["location"] == "/sinop/gerze/boya"


@needs_db
async def test_sitemap_lists_every_product_beyond_one_map(client, out, monkeypatch):  # noqa: F811
    """Buyuk katalog: aramaya acik her urun haritaya girer; sigmayani sonraki parcada durur, eskiler dusmez."""
    import re

    from app.api import routes
    from app.config import get_settings
    iid, _ = await _job(client, listed=False)
    n = routes.SITEMAP_CHUNK + 500
    with psycopg.connect(ADMIN, autocommit=True) as c:
        owner = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
        c.execute("SET session_replication_role = replica")     # tetik ve bag denetimi 40.000 satirda dakikalar surer
        try:
            c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
                         SELECT %s, 'listing', 'haritalik ürün ' || g, 'public', 'active', 'deneme_harita', jsonb_build_object('type', 'giyim',
                                'search_terms', 'g4', 'expires_at', now() + interval '1 day', 'photos', jsonb_build_array(repeat('a', 32)))
                           FROM generate_series(1, %s) g""", (owner, n))
            monkeypatch.setattr(routes, "_SITEMAP", None)
            monkeypatch.setattr(get_settings(), "sitemap_seconds", 900)     # parcalar ayni kurulumu kullanir
            idx = (await out("/sitemap.xml")).text
            parts = re.findall(r"<loc>https?://[^/]+(/sitemap/\d+\.xml)</loc>", idx)
            assert len(parts) >= 2
            maps = [(await out(p)).text for p in parts]
        finally:
            c.execute("DELETE FROM core.nodes WHERE source = 'deneme_harita'")
            routes._SITEMAP = None
    found = [u for m in maps for u in re.findall(r"/is/haritalik-urun-\d+-[0-9a-f]+", m)]
    assert len(found) == len(set(found)) == n
    assert all(m.count("<url>") <= routes.SITEMAP_CHUNK for m in maps)
