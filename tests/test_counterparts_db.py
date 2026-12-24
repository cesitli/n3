"""Her isin karsi tarafi (102, agent/counterparts.py): rol x tur x islem x konu; is basina 6 oneri, isletme ayrintisi."""
import json
from urllib.parse import unquote
from uuid import uuid4

import psycopg
import pytest

from app.llm import client as llm
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest, _to_pick, client, pytestmark  # noqa: F401
from tests.test_places_db import galeri, places  # noqa: F401


class Bilen(FakeProvider):
    """Karsi tarafi secen model: ne soruldugunu saklar."""
    tier = 1

    def __init__(self, **answer):
        super().__init__()
        self.asked, self.answer = [], {"kategoriler": {"deneme_oto_galeri": "oto galeri", "uydurma_kategori": "x"}, "yedek": {},
                                       "ad_kokleri": ["galeri"], "isletme_adi": "oto galeri", "tur_uygun": False, **answer}

    async def complete_json(self, system, user, *, purpose, **kw):
        r = await super().complete_json(system, user, purpose=purpose, **kw)
        if purpose == "counterpart":
            self.asked.append(json.loads(user))
            r.text = json.dumps(self.answer)
        return r


async def _is(cl, c, mesaj, **matris):
    """Yeni is; kural tabanli model nesne adlandirmaz, matrisi biz yazariz."""
    iid = (await cl.post("/v1/chat", json={"message": mesaj, "new": True})).json()["intent_id"]
    c.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s", (json.dumps({"matrix": matris}), iid))
    r = await cl.post(f"/v1/jobs/{iid}/place", json={"city": "Samsun", "district": "Testköy"})
    assert r.status_code == 200, r.text
    return iid


@pytest.fixture
def bilen(galeri):  # noqa: F811
    from app.agent import counterparts

    galeri.execute("DELETE FROM core.counterparts")
    m = Bilen()
    llm.set_provider(m)
    yield m, galeri
    galeri.execute("DELETE FROM core.counterparts")
    counterparts._failed.clear()


async def test_seller_and_untyped_jobs_get_counterparts(client, bilen):  # noqa: F811
    """Satana rakibi degil alicisi, turu olmayan ise de uygun isletme gelir; ayni tarif bir kez sorulur."""
    m, c = bilen
    konu = "antika saat " + uuid4().hex[:6]
    cl = await _guest(client)
    iid = await _is(cl, c, "Bunu satmak istiyorum, kimseye söyleme", object=konu, action="satmak", need="saatini satmak")
    # Ana ekran modeli beklemez: isin bekledigini soyler, tek is istegi doldurur
    home = (await cl.get("/v1/home/suggestions")).json()
    g = next(g for g in home["groups"] if g["for_id"] == iid)
    assert g["pending"] is True and not m.asked
    hizli = (await cl.get(f"/v1/jobs/{iid}/finds?bekle=false")).json()["finds"]
    assert hizli["pending"] and hizli["local"] is None and not m.asked
    g = (await cl.get(f"/v1/home/suggestions/{iid}")).json()["group"]
    assert len(g["items"]) == 6 and all("Galeri" in x["title"] and x["label"] == "oto galeri" for x in g["items"]) and "pending" not in g
    # Modele isin kisa tarifi gider, kullanicinin cumlesi gitmez; rehberde olmayan kategori yazilmaz
    assert len(m.asked) == 1 and m.asked[0]["is"]["taraf"] == "sunan" and m.asked[0]["is"]["konu"] == konu
    assert "kimseye" not in json.dumps(m.asked[0], ensure_ascii=False) and "deneme_oto_galeri" in m.asked[0]["seyrek"]
    assert c.execute("SELECT cats FROM core.counterparts").fetchall() == [(["deneme_oto_galeri"],)]
    assert c.execute("SELECT count(*) FROM core.counterparts x WHERE x::text ILIKE '%%antika%%'").fetchone()[0] == 0   # tarif saklanmaz

    iki = await _guest(client)
    iid = await _is(iki, c, "Satmak istiyorum", object=konu, action="satmak")
    f = (await iki.get(f"/v1/jobs/{iid}/finds")).json()["finds"]
    assert f["side"] == "supply" and len(f["local"]["items"]) == 6 and len(m.asked) == 1


async def test_action_changes_the_counterpart(client, bilen):  # noqa: F811
    """Ayni konu, baska islem: ayri sorulur. "Uyan yok" da cevaptir; hassas is hic sorulmaz."""
    m, c = bilen
    konu = "tekne " + uuid4().hex[:6]
    cl = await _guest(client)
    a = await _is(cl, c, "Bunu tamir ettirmek istiyorum", object=konu, action="tamir ettirmek")
    assert (await cl.get(f"/v1/jobs/{a}/finds")).json()["finds"]["local"]["items"]
    m.answer = {"kategoriler": {}, "isletme_adi": None}
    b = await _is(cl, c, "Bunu tamir ettirmek istiyorum", object=konu, action="hediye etmek")
    for _ in range(2):
        assert (await cl.get(f"/v1/jobs/{b}/finds")).json()["finds"]["local"] is None
    assert [x["is"]["islem"] for x in m.asked] == ["tamir ettirmek", "hediye etmek"]
    gizli = await _is(cl, c, "Bunu tamir ettirmek istiyorum", object=konu, action="göstermek")
    c.execute("UPDATE core.intents SET constraints = constraints || '{\"sensitive_flag\": true}' WHERE id = %s", (gizli,))
    await cl.get(f"/v1/jobs/{gizli}/finds")
    assert len(m.asked) == 2


async def test_core_checks_what_the_model_writes(client, bilen):  # noqa: F811
    _, c = bilen
    cl = await _guest(client)
    iid = await _is(cl, c, "Bunu tamir ettirmek istiyorum", object="x")
    me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
    yaz = "SELECT core.counterpart_set(%s, %s::text[], '{}', '{}', %s, '{}', false)"
    for key, cats, ad, hata in (("a" * 64, ["uydurma_kategori"], None, psycopg.errors.InvalidParameterValue),
                                ("a" * 64, ["deneme_oto_galeri"], "gizli\u200bad", psycopg.errors.InvalidParameterValue),
                                ("anahtar değil", ["deneme_oto_galeri"], None, psycopg.errors.CheckViolation)):
        with pytest.raises(hata), c.transaction():
            c.execute("SELECT set_config('app.owner_id', %s, true)", (str(me),))
            c.execute(yaz, (key, cats, ad))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():    # oturumsuz yazilmaz
        c.execute(yaz, ("b" * 64, ["deneme_oto_galeri"], None))


async def test_model_silent_falls_back_to_the_type(client, bilen):  # noqa: F811
    """Model cevap veremezse eski yol: turun kendi eslemesi; satana isletme cikmaz, ekran bozulmaz."""
    m, c = bilen
    m.answer = {"bozuk": True, "kategoriler": None}
    cl = await _guest(client)
    iid = await _is(cl, c, "Evimi boyatmak istiyorum", object="duvar " + uuid4().hex[:6], action="boyatmak")
    f = (await cl.get(f"/v1/jobs/{iid}/finds")).json()["finds"]
    assert f["local"]["items"][0]["name"] == "Testköy Boya Badana"
    iid = await _is(cl, c, "Bisikletimi satmak istiyorum", object="bisiklet " + uuid4().hex[:6], action="satmak")
    assert (await cl.get(f"/v1/jobs/{iid}/finds")).json()["finds"]["local"] is None


async def test_far_businesses_when_the_city_has_none(client, bilen):  # noqa: F811
    """Ilde hic yoksa en yakin illerdekiler, uzakligiyla gelir."""
    _, c = bilen
    nokta = "UPDATE core.nodes SET geom = extensions.st_setsrid(extensions.st_makepoint(%s, %s), 4326)::extensions.geography"
    c.execute(nokta + " WHERE source_ref LIKE 't-Galeri-%%'", (36.3, 41.3))
    c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, source_confidence, city, district, geom, attributes)
                 SELECT owner_id, 'provider', 'Uzak il işletmesi', 'public', 'active', 'overture', 't-uzak', 0.8, 'Testil', 'Uzak',
                        extensions.st_setsrid(extensions.st_makepoint(30, 40), 4326)::extensions.geography, '{"categories": ["cafe"]}'
                   FROM core.nodes WHERE source_ref = 't-1'""")
    from tests.test_places_db import _refresh
    _refresh(c)
    from app.catalog import Trade
    from app.db.pool import anon_tx
    from app.places import search
    async with anon_tx() as conn:
        r = await search.nearby(conn, Trade(key="x", label="galeri", cats=("deneme_oto_galeri",)), "Testil", None, far=True)
        assert len(r["items"]) == 6 and all(300 < x["km"] < 800 and x["city"] == "Samsun" for x in r["items"]) and r["far"] == 6
        assert (await search.nearby(conn, Trade(key="x", label="galeri", cats=("deneme_oto_galeri",)), "Testil", None))["items"] == []


async def test_three_sponsored_of_six_and_seen(client, bilen):  # noqa: F811
    """Is basina en cok 3 sponsorlu, 6 kayit; organik sira ayni, sponsorlu yer bossa organik doldurur."""
    _, c = bilen
    konu = "zurna " + uuid4().hex[:6]
    cl = await _guest(client)
    await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    sahip = c.execute("SELECT owner_id FROM core.intents ORDER BY created_at DESC LIMIT 1").fetchone()[0]
    ids = []
    try:
        for i in range(5):
            lid = c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, attributes)
                               VALUES (%s, 'listing', %s, 'public', 'active', %s) RETURNING id""",
                            (sahip, f"Zurnacı {konu} {i}", json.dumps({"topic": konu, "side": "supply", "expires_at": "2030-01-01T00:00:00Z"}))).fetchone()[0]
            ids.append(lid)
        cl = await _guest(client)
        iid = await _is(cl, c, "Bunu tamir ettirmek istiyorum", object=konu, action="tamir ettirmek")
        one = lambda: cl.get(f"/v1/home/suggestions/{iid}")  # noqa: E731
        g = (await one()).json()["group"]
        assert len(g["items"]) == 6 and not any(x.get("sponsored") for x in g["items"])
        assert {"listing_id", "node_id"} == {k for x in g["items"] for k in x if k in ("listing_id", "node_id")}   # iki kaynak da var
        for lid in ids[:4]:
            c.execute("""INSERT INTO core.sponsorships (owner_id, listing_id, starts_on, ends_on, days, day_kurus, idem_key)
                         VALUES (%s, %s, current_date - 1, current_date + 1, 3, 100, %s)""", (sahip, lid, f"deneme-{lid}"))
        g = (await one()).json()["group"]
        ads = [x for x in g["items"] if x.get("sponsored")]
        assert len(g["items"]) == 6 and len(ads) == 3 and g["items"][:3] == ads and all(x["why"] for x in ads)
        assert len({x.get("listing_id") or x["node_id"] for x in g["items"]}) == 6
        f = (await cl.get(f"/v1/jobs/{iid}/finds")).json()["finds"]
        assert len(f["sponsored"]) == 3 and len(f["suggestions"]) == 5                # organik liste kisalmaz
        # gosterim ekrana gelince sayilir
        say = "SELECT sum(impressions) FROM core.sponsorships WHERE owner_id = %s"
        assert c.execute(say, (sahip,)).fetchone()[0] == 0
        r = await cl.post("/v1/sponsored/seen", json={"ids": [x["sponsorship_id"] for x in ads]})
        assert r.status_code == 200 and c.execute(say, (sahip,)).fetchone()[0] == 3
        assert (await cl.post("/v1/sponsored/seen", json={"ids": [str(uuid4())] * 4})).status_code == 422
    finally:
        c.execute("DELETE FROM core.nodes WHERE id = ANY(%s)", (ids,))


async def test_place_detail_and_ready_message(client, bilen):  # noqa: F811
    """Isletmenin acik verideki bilgileri; mesajda yalniz karsi tarafa giden bilgiler olur, platform gondermez."""
    _, c = bilen
    cl = await _guest(client)
    iid = await _is(cl, c, "Evimi boyatmak istiyorum", object="ev", action="boyatmak")
    c.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s", (json.dumps({"answers": [
        {"id": "a", "label": "Oda sayısı", "value": "3", "shared": True}, {"id": "b", "label": "Bütçem", "value": "gizli tutar", "shared": False}]}), iid))
    nid = c.execute("""UPDATE core.nodes SET attributes = attributes || '{"address": "Liman Cad. 3", "website": "javascript:alert(1)"}'
                        WHERE source_ref = 't-1' RETURNING id""").fetchone()[0]
    p = (await cl.get(f"/v1/jobs/{iid}/places/{nid}")).json()["place"]
    assert p["name"] == "Testköy Boya Badana" and p["address"] == "Liman Cad. 3" and p["tel"] == "tel:+905321110001"
    assert p["website"] is None and p["map"].startswith("https://") and p["can_ask"] is False          # ozet henuz onaylanmadi
    mesaj = unquote(p["wa_link"])
    assert mesaj.startswith("https://wa.me/905321110001?text=Merhaba") and "Oda sayısı: 3" in mesaj and "gizli" not in mesaj
    assert (await cl.get(f"/v1/jobs/{iid}/places/{uuid4()}")).status_code == 404
    c.execute("UPDATE core.intents SET constraints = constraints || '{\"sensitive_flag\": true}' WHERE id = %s", (iid,))
    assert "Oda" not in unquote((await cl.get(f"/v1/jobs/{iid}/places/{nid}")).json()["place"]["wa_link"])
    baska = await _guest(client)
    assert (await baska.get(f"/v1/jobs/{iid}/places/{nid}")).status_code == 404
