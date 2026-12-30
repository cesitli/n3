"""Pencerenin sagi (agent/peers): ayni urun ya da hizmeti verenler, yalniz herkese acik kayit ve kendi yazdiklari fiyat."""
from uuid import uuid4

import pytest

from app import catalog, directory
from app.agent import peers
from app.agent.booking import KIND
from tests.test_flow_db import ADMIN, client  # noqa: F401
from tests.test_listing_speed_db import _hesap, _yaz, c  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
SON = "2099-01-01T00:00:00Z"


def _tur():
    return next(t for t in directory.page_types() if not catalog.closed_in(t.key) and catalog.search_policy(t.key) == "default")


async def _sayfa(c, t, ad, ilce, sunulan, **ek):  # noqa: F811
    a = {"kind": KIND, "side": "supply", "search": True, "type": t.key, "type_label": t.label, "expires_at": SON,
         "place": {"city": "Van", "district": ilce}, "offerings": sunulan, **ek}
    return await _yaz(c, await _hesap(c), ad, a, city="Van", district=ilce)


async def _ilan(c, t, ad, taraf, tutar=None, **ek):  # noqa: F811
    a = {"kind": "sell_asset", "side": taraf, "type": t.key, "search_terms": "g4", "expires_at": SON, "topic": ad.lower(),
         "area": {"city": "Van", "district": "Edremit"}, "fields": [{"label": "Fiyat", "value": tutar}] if tutar else [], **ek}
    return await _yaz(c, await _hesap(c), ad, a)


async def test_isletmenin_yaninda_ayni_hizmeti_verenler_fiyatiyla(c):  # noqa: F811
    t, k = _tur(), uuid4().hex[:6]
    ben = await _sayfa(c, t, f"Ben {k}", "Edremit", [{"name": "Oda temizliği", "price_try": 500}])
    ucuz = await _sayfa(c, t, f"Uzak {k}", "Gevaş", [{"name": "Başka iş", "price_try": 90}, {"name": "Oda temizliği", "price_try": 450}])
    yakin = await _sayfa(c, t, f"Yakın {k}", "Edremit", [{"name": "Oda temizliği", "price_try": 600}])
    fiyatsiz = await _sayfa(c, t, f"Yazmayan {k}", "Edremit", [{"name": "Oda temizliği"}])
    await _sayfa(c, t, f"Kapalı {k}", "Edremit", [{"name": "Oda temizliği", "price_try": 1}], search=False)
    await _sayfa(c, t, f"Gizli {k}", "Edremit", [{"name": "Oda temizliği", "price_try": 1}], unlisted=True)
    await _ilan(c, t, f"Arayan {k}", "demand", "300 TL")
    await c.execute("SET LOCAL ROLE n3_app")
    r = await peers.of(c, ben)
    assert r["kind"] == "business"
    bizim = [x for x in r["items"] if x["name"].endswith(k)]
    assert [x["listing_id"] for x in bizim] == [str(yakin), str(ucuz), str(fiyatsiz)], bizim      # fiyatini yazan, sonra yakin
    assert bizim[1]["lines"] == [{"name": "Oda temizliği", "price": "450 TL"}] and bizim[2]["lines"] == []


async def test_talebin_yaninda_yalniz_talepler_ilanin_yaninda_ilanlar(c):  # noqa: F811
    t, k = _tur(), uuid4().hex[:6]
    ilan, ilan2 = await _ilan(c, t, f"Zurna {k}", "supply", "1.000 TL"), await _ilan(c, t, f"Zurna takımı {k}", "supply", "1.200 TL")
    talep, talep2 = await _ilan(c, t, f"Zurna {k}", "demand"), await _ilan(c, t, f"Zurna aranıyor {k}", "demand")
    satan = await _sayfa(c, t, f"Zurnacı {k}", "Edremit", [{"name": f"Zurna {k}", "price_try": 900}])
    await _sayfa(c, t, f"İlgisiz {k}", "Edremit", [{"name": "Davul", "price_try": 5}])
    await c.execute("SET LOCAL ROLE n3_app")
    bul = lambda r: {x["listing_id"] for x in r["items"] if k in x["name"]}      # noqa: E731
    r = await peers.of(c, ilan)
    assert r["kind"] == "supply" and bul(r) == {str(ilan2), str(satan)}, r
    assert next(x for x in r["items"] if x["listing_id"] == str(ilan2))["lines"] == [{"name": None, "price": "1.200 TL"}]
    r = await peers.of(c, talep)
    assert r["kind"] == "demand" and bul(r) == {str(talep2)}, r


async def test_sahibine_ve_fiyati_kapali_turde_gosterilmez(c):  # noqa: F811
    t, k = _tur(), uuid4().hex[:6]
    ben = await _sayfa(c, t, f"Ben {k}", "Edremit", [{"name": "Oda", "price_try": 5}])
    await _sayfa(c, t, f"Öbür {k}", "Edremit", [{"name": "Oda", "price_try": 6}])
    sahibi = (await (await c.execute("SELECT owner_id FROM core.nodes WHERE id = %s", (ben,))).fetchone())["owner_id"]
    assert (await peers.of(c, ben, viewer=sahibi))["items"] == []
    assert (await peers.of(c, ben))["items"]
    kapali = next((x for x in catalog.current().types.values() if "price" in catalog.closed_in(x.key)), None)
    if kapali:
        a, _ = await _sayfa(c, kapali, f"Bir {k}", "Edremit", []), await _sayfa(c, kapali, f"İki {k}", "Edremit", [])
        assert (await peers.of(c, a))["items"] == []
    assert (await peers.of(c, uuid4()))["items"] == []


async def test_adres_oturumsuz_acilir(client):  # noqa: F811
    client.cookies.clear()
    r = await client.get(f"/v1/peers/{uuid4()}")
    assert r.status_code == 200 and r.json()["items"] == []
