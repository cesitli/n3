"""Cok urunlu hesapta ve buyuk rehberde arama islevleri (123): eski yoldan alinan sonucun aynisi, yalniz herkese acik kayit."""
import json
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from app import catalog, directory
from app.agent.booking import KIND, role_listings
from app.places import search
from app.places.trades import Trade
from tests.test_flow_db import ADMIN

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
ISLEVLER = ("listing_posts(text, text, text[], text, integer)", "role_listings(uuid, text, uuid, text, integer)",
            "places_find(text[], text[], text, text, text, boolean, text, text, text, integer)", "places_far(text[], text, extensions.geography, integer)")


@pytest.fixture
async def c():
    """Yonetici baglantisi; ne yazilirsa geri alinir. Sorgular uygulamanin roluyle (n3_app) kosar."""
    async with await psycopg.AsyncConnection.connect(ADMIN, row_factory=dict_row) as conn:
        yield conn
        await conn.rollback()


async def _yaz(c, owner, ad, attrs, **kw) -> str:
    r = {"owner_id": owner, "kind": "listing", "name": ad, "visibility": "public", "status": "active", "source": "user",
         "source_ref": f"hiz-{uuid4().hex}", "city": None, "district": None, "source_confidence": None, "attributes": json.dumps(attrs), **kw}
    cur = await c.execute(f"INSERT INTO core.nodes ({', '.join(r)}) VALUES ({', '.join(['%s'] * len(r))}) RETURNING id", list(r.values()))
    return (await cur.fetchone())["id"]


async def _hesap(c):
    o = (await (await c.execute("INSERT INTO core.nodes (kind, name) VALUES ('person', 'Hız denemesi') RETURNING id")).fetchone())["id"]
    await c.execute("UPDATE core.nodes SET owner_id = id WHERE id = %s", (o,))
    return o


async def _iki_yoldan(c, sor) -> list:
    """Once islevlerle, sonra islevler yokken (123 calistirilmamis sunucu); ikisi de ayni olmali."""
    await c.execute("SET LOCAL ROLE n3_app")
    yeni = await sor()
    await c.execute("RESET ROLE")
    async with c.transaction(force_rollback=True):
        for f in ISLEVLER:
            await c.execute(f"DROP FUNCTION core.{f}")
        await c.execute("SET LOCAL ROLE n3_app")
        eski = await sor()
    assert yeni == eski
    return yeni


async def test_ilan_ve_talepler_ayni_ve_yalniz_acik_olanlar(c):
    o, t = await _hesap(c), next(t for t in directory.listed_types() if "sell_asset" in t.routes or t.routes)
    a = {"kind": "sell_asset", "side": "supply", "type": t.key, "search_terms": "g4", "role_ref": "r1", "expires_at": "2099-01-01T00:00:00Z",
         "area": {"city": "Sinop", "district": "Gerze"}}
    acik = [await _yaz(c, o, "Gerze ilanı", a), await _yaz(c, o, "Boyabat ilanı", {**a, "area": {"city": "Sinop", "district": "Boyabat"}})]
    await _yaz(c, o, "Kapalı", a, visibility="private")
    await _yaz(c, o, "Arşiv", a, status="archived")
    await _yaz(c, o, "Bağlantıyla", {**a, "unlisted": True})
    await _yaz(c, o, "Süresi bitmiş", {**a, "expires_at": "2020-01-01T00:00:00Z"})
    sayfa = await _yaz(c, o, "Sayfa", {**a, "kind": KIND})
    il = await _iki_yoldan(c, lambda: directory.post_rows(c, "Sinop", None, t.key))
    assert {x["name"] for x in il if x["name"] in ("Gerze ilanı", "Boyabat ilanı", "Kapalı", "Arşiv", "Bağlantıyla", "Süresi bitmiş", "Sayfa")} == {"Gerze ilanı", "Boyabat ilanı"}
    ilce = await _iki_yoldan(c, lambda: directory.post_rows(c, "Sinop", "Gerze", t.key))
    assert "Gerze ilanı" in {x["name"] for x in ilce} and "Boyabat ilanı" not in {x["name"] for x in ilce}
    # Isletme sayfasindaki "İlanları": ayni rolun acik ilanlari; sayfanin kendisi ve baska rol yok
    await _yaz(c, o, "Başka rol", {**a, "role_ref": "r2"})
    rol = await _iki_yoldan(c, lambda: role_listings(c, o, "r1", sayfa))
    assert {"Gerze ilanı", "Boyabat ilanı"} <= {x["title"] for x in rol} and {str(i) for i in acik} <= {x["listing_id"] for x in rol}
    assert not {"Kapalı", "Arşiv", "Süresi bitmiş", "Sayfa", "Başka rol"} & {x["title"] for x in rol}


async def test_rehber_aramasi_ayni(c):
    k = f"deneme_{uuid4().hex[:8]}"
    trade = Trade(key="deneme", label="Deneme", words=(), cats=(k,))
    kaynak = (await (await c.execute("SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'overture_places'")).fetchone())["id"]

    async def yer(ad, il, ilce, lon, tel="+905321110001", **kw):
        i = await _yaz(c, kaynak, ad, {"category": k, "categories": [k], **({"phone": tel, "phone_mobile": True} if tel else {})},
                       kind="provider", source="overture", city=il, district=ilce, source_confidence=0.8, **kw)
        await c.execute("UPDATE core.nodes SET geom = extensions.st_setsrid(extensions.st_makepoint(%s, 41), 4326)::extensions.geography WHERE id = %s", (lon, i))
    await yer("Gerze Bir", "Sinop", "Gerze", 35.2)
    await yer("Boyabat Bir", "Sinop", "Boyabat", 34.8)
    await yer("Kapanmış", "Sinop", "Gerze", 35.2, status="archived")
    await yer("Yakın", "Samsun", "İlkadım", 36.3)
    await yer("Uzak", "Artvin", "Hopa", 41.4)
    await yer("Uzak telefonsuz", "Artvin", "Hopa", 41.4, tel=None)
    ad = lambda rows: [r["name"] for r in rows]  # noqa: E731
    assert ad(await _iki_yoldan(c, lambda: search._fetch(c, trade, "Sinop", None))) == ["Boyabat Bir", "Gerze Bir"]
    assert ad(await _iki_yoldan(c, lambda: search._fetch(c, trade, "Sinop", "Gerze"))) == ["Gerze Bir"]
    assert ad(await _iki_yoldan(c, lambda: search._fetch(c, trade, "Sinop", None, not_district="Gerze"))) == ["Boyabat Bir"]
    assert ad(await _iki_yoldan(c, lambda: search._nearest(c, trade, "Sinop", 10))) == ["Yakın", "Uzak"]


async def test_rehberde_cok_isletme_varsa_en_uygunlar_gelir(c, monkeypatch):
    """Sinirdan cok kayit uyuyorsa rastgele degil en uygun olanlar: SQL'deki sira search._score ile ayni."""
    k, yan = f"deneme_{uuid4().hex[:8]}", f"yan_{uuid4().hex[:8]}"
    kaynak = (await (await c.execute("SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'overture_places'")).fetchone())["id"]
    trade = Trade(key="deneme", label="Deneme", words=(), cats=(k,), near=(yan,), name_words=("musluk", "su tesisat"), avoid=("oto",))
    adlar = ["Şahin Yapı", "Musluğum Usta", "Su Tesisatı Işık", "Oto Musluk", "İnci Dolap", "Dolabım", "Çelik", "Muslukçu"]
    for i in range(48):
        cats = [[k], [yan], [yan, k]][i % 3]
        await _yaz(c, kaynak, f"{adlar[i % 8]} {i:02}", {"category": cats[0], "categories": cats, **({} if i % 5 == 0 else {"phone": "+905321110001", "phone_mobile": i % 2 == 0})},
                   kind="provider", source="overture", city="Sinop", district="Gerze", source_confidence=round(0.5 + i / 100, 2))
    await c.execute("SET LOCAL ROLE n3_app")
    for t in (trade, replace(trade, places_by_model=True)):
        for own in ((), ("dolap",)):
            monkeypatch.setattr(search, "FOUND_MAX", 500)
            hepsi = [r["name"] for r in await search._fetch(c, t, "Sinop", None, own=own)]
            assert 10 < len(hepsi) < 48 and not any("Oto" in x for x in hepsi)
            monkeypatch.setattr(search, "FOUND_MAX", 7)
            assert [r["name"] for r in await search._fetch(c, t, "Sinop", None, own=own)] == hepsi[:7]
    assert (await search.nearby(c, trade, "Sinop", "Gerze"))["more"]


async def test_oneri_bakanin_kendi_kaydini_getirmez(c):
    ben, oteki = await _hesap(c), await _hesap(c)
    a = {"side": "supply", "topic": "zumrutlu nihale", "expires_at": "2099-01-01T00:00:00Z"}
    await _yaz(c, ben, "Benim", a)
    onun = await _yaz(c, oteki, "Onun", a)
    bul = "SELECT id FROM core.listing_like('zumrutlu nihale', ARRAY['zumrutlu', 'nihale'], 0.5::real, 'demand', 7)"
    await c.execute("SELECT set_config('app.owner_id', %s, true)", (str(ben),))
    await c.execute("SET LOCAL ROLE n3_app")
    assert [r["id"] for r in await (await c.execute(bul)).fetchall()] == [onun]


def test_giris_sayfasi_turleri_katalog_degisince_yenilenir():
    once = directory.page_types()
    assert once is directory.page_types()          # her sayfa acilisinda yeniden kurulmaz
    try:
        catalog.set_current(None)
        assert directory.page_types() is not once and [t.key for t in directory.page_types()]
    finally:
        catalog.set_current(None)
