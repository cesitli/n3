"""Yerel isletmeler uctan uca: 'Platformda uygun kisiler' blogu ve 'Bunlara teklif baglantisi hazirla'.

004_places.sql yuklu bir test veritabani ister (yoksa atlanir). Kendi isletmelerini sahte bir ilcede
('Testköy', Samsun) olusturur ve test sonunda siler.
"""
import csv
import json
import pathlib
import shutil
import subprocess

import psycopg
import pytest

from tests.test_flow_db import ADMIN, _guest, _to_pick, client  # noqa: F401


async def _to_pick_at(cl, message, city, district):
    """_to_pick gibi, ama kartta verilen konumla (il + ilce)."""
    b = (await cl.post("/v1/chat", json={"message": message})).json()
    r = await cl.post("/v1/cards/answer", json={"card_id": b["card"]["card_id"], "answers": {
        "urgency": {"value": "this_week"}, "area": {"value": {"area_id": city, "district": district, "radius": 25}}}})
    r = await cl.post("/v1/cards/answer", json={"card_id": r.json()["card"]["card_id"], "action": "confirm",
                                                 "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    return b["intent_id"]

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")

PLACES = [
    # ref, ad, ilce, kategoriler, telefon
    ("t-1", "Testköy Boya Badana", "Testköy", ["painting"], "+905321110001"),
    ("t-2", "Yıldız Yapı Dekorasyon", "Testköy", ["building_or_construction_service"], "+903621110002"),
    ("t-3", "Testköy Oto Kaporta Boya", "Testköy", ["automotive_repair"], "+905321110003"),
    ("t-4", "Mytaş", "Testköy", ["building_or_construction_service"], "+905321110004"),
    ("t-5", "Uzak Boyacı", "Testyurt", ["painting"], "+905321110005"),
    ("t-6", "Telefonsuz Boya", "Testköy", ["painting"], None),
]


def _refresh(c):
    c.execute("REFRESH MATERIALIZED VIEW core.place_areas")
    from app.places import search
    search.reset_cache()


@pytest.fixture
def places():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regclass('core.place_areas')").fetchone()[0]:
            pytest.skip("004_places.sql yuklu degil")
        src = c.execute("""SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source'
                            AND name = 'overture_places'""").fetchone()[0]
        c.execute("DELETE FROM core.nodes WHERE source = 'overture' AND source_ref LIKE 't-%'")
        ids = {}
        for ref, name, dist, cats, phone in PLACES:
            attrs = {"category": cats[0], "categories": cats, "phone": phone,
                     "phone_mobile": bool(phone and phone.startswith("+905"))}
            ids[ref] = c.execute(
                """INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref,
                                           source_confidence, city, district, attributes)
                   VALUES (%s,'provider',%s,'public','active','overture',%s,0.8,'Samsun',%s,%s) RETURNING id""",
                (src, name, ref, dist, json.dumps(attrs))).fetchone()[0]
        _refresh(c)
        yield {k: str(v) for k, v in ids.items()}
        c.execute("DELETE FROM core.nodes WHERE source = 'overture' AND source_ref LIKE 't-%'")
        _refresh(c)


@pytest.fixture
def vitrin_bos():
    """Baska denemelerin yayinda biraktigi kayitlar onerilere karismasin (deneme sirasindan bagimsiz); sonunda geri gelir."""
    with psycopg.connect(ADMIN, autocommit=True) as c:
        ids = [x[0] for x in c.execute("""UPDATE core.nodes SET status = 'archived'
                                           WHERE kind = 'listing' AND status = 'active' RETURNING id""").fetchall()]
        yield
        c.execute("UPDATE core.nodes SET status = 'active' WHERE id = ANY(%s)", (ids,))


async def test_local_businesses_and_links(client, places):  # noqa: F811
    cl = await _guest(client)
    iid = await _to_pick_at(cl, "Evimi boyatmak istiyorum", "Samsun", "testköy")
    m = (await cl.get(f"/v1/jobs/{iid}/match")).json()
    loc = m["local"]
    assert loc["trade"] == "boyacı" and not loc["needs_place"]
    assert loc["place"] == {"city": "Samsun", "district": "Testköy", "by": "answer"}  # kartta secilen konum
    names = [x["name"] for x in loc["items"]]
    assert names[0] == "Testköy Boya Badana"                      # dogrudan kategori once
    assert "Yıldız Yapı Dekorasyon" in names                       # genis kategori + adda is
    assert "Testköy Oto Kaporta Boya" not in names and "Mytaş" not in names
    assert "Uzak Boyacı" not in names                              # ilcede yeterli aday var
    assert "+90" not in json.dumps(m)                              # telefon istemciye gitmez
    reach = {x["name"]: x["reach"] for x in loc["items"]}
    assert reach["Yıldız Yapı Dekorasyon"] == "phone" and reach["Telefonsuz Boya"] is None

    r = await cl.post(f"/v1/intents/{iid}/providers",
                      json={"places": [places["t-1"], places["t-2"]]})
    assert r.status_code == 200, r.text
    links = {x["name"]: x for x in r.json()["links"]}
    assert links["Testköy Boya Badana"]["wa_link"].startswith("https://wa.me/905321110001?text=")
    assert links["Yıldız Yapı Dekorasyon"]["tel"] == "tel:+903621110002"
    assert "/q/" in links["Yıldız Yapı Dekorasyon"]["link"]

    loc = (await cl.get(f"/v1/jobs/{iid}/match")).json()["local"]
    asked = {x["name"] for x in loc["items"] if x["asked"]}
    assert asked == {"Testköy Boya Badana", "Yıldız Yapı Dekorasyon"}
    job = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert job["links"] == 2

    # telefonu olmayan isletme secilemez; 5'ten fazla secilemez
    r = await cl.post(f"/v1/intents/{iid}/providers", json={"places": [places["t-6"]]})
    assert r.status_code == 422
    r = await cl.post(f"/v1/intents/{iid}/providers", json={"places": [places["t-1"]] * 6})
    assert r.status_code == 422

    # isletmenin ham telefonu kullanicinin dugumunde saklanmaz (yalniz HMAC)
    with psycopg.connect(ADMIN) as c:
        attrs = c.execute("""SELECT attributes FROM core.nodes WHERE kind = 'provider_contact'
                              AND attributes ->> 'place_node_id' = %s""", (places["t-1"],)).fetchone()[0]
    assert "phone_hmac" in attrs and "+90" not in json.dumps(attrs)


async def test_place_picker_and_widening(client, places):  # noqa: F811
    cl = await _guest(client)
    iid = await _to_pick(cl, "Evimi boyatmak istiyorum")
    loc = (await cl.get(f"/v1/jobs/{iid}/match")).json()["local"]
    assert loc["place"]["city"] == "Samsun" and loc["place"]["by"] == "answer"

    r = await cl.get("/v1/places?city=Samsun")
    assert {"name": "Testyurt", "n": 1} in r.json()["districts"]
    assert any(c["name"] == "Samsun" for c in (await cl.get("/v1/places")).json()["cities"])

    assert (await cl.post(f"/v1/jobs/{iid}/place", json={"city": "Atlantis"})).status_code == 422
    assert (await cl.post(f"/v1/jobs/{iid}/place", json={"city": "Samsun", "district": "Yok"})).status_code == 422
    r = await cl.post(f"/v1/jobs/{iid}/place", json={"city": "Samsun", "district": "Testyurt"})
    assert r.status_code == 200, r.text
    loc = (await cl.get(f"/v1/jobs/{iid}/match")).json()["local"]
    assert loc["place"]["by"] == "user" and loc["count_here"] == 1 and loc["widened"]
    names = [x["name"] for x in loc["items"]]
    assert names[0] == "Uzak Boyacı" and "Testköy Boya Badana" in names


async def test_no_trade_no_local_block(client, places):  # noqa: F811
    cl = await _guest(client)
    iid = await _to_pick(cl, "Arabamı satmak istiyorum")
    assert (await cl.get(f"/v1/jobs/{iid}/match")).json()["local"] is None


async def test_finds_while_questions_continue(client, places, vitrin_bos):  # noqa: F811
    """Oneriler ozet onayini beklemez: ilk soru ekrandayken yakindaki isletmeler gelir (sohbette ve pencerede)."""
    cl = await _guest(client)
    ilk = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    f = (await cl.get(f"/v1/jobs/{ilk}/finds")).json()["finds"]
    assert f["local"]["needs_place"]                                # yer bilinmiyor: sorulur, uydurulmaz
    home = (await cl.get("/v1/home/suggestions")).json()             # baska denemenin yayini da uyabilir: isletme cikmaz
    assert "local" not in home and (home["items"] or home["waiting"] == [
        {"for": "Evimi boyatmak istiyorum", "for_id": ilk, "needs_place": True}])
    r = await cl.post(f"/v1/jobs/{ilk}/place", json={"city": "Samsun", "district": "Testköy"})
    assert r.status_code == 200, r.text
    f = (await cl.get(f"/v1/jobs/{ilk}/finds")).json()["finds"]
    assert f["local"]["items"][0]["name"] == "Testköy Boya Badana" and "+90" not in json.dumps(f)
    home = (await cl.get("/v1/home/suggestions")).json()["local"]
    assert home[0]["title"] == "Testköy Boya Badana" and home[0]["for_id"] == ilk and len(home) <= 3

    # Ayni roldeki yeni iste yer henuz sorulmadi: onceki isin yeriyle aranir, ise yazilmaz
    iki = (await cl.post("/v1/chat", json={"message": "Dükkanımı boyatmak istiyorum", "new": True})).json()["intent_id"]
    assert iki != ilk
    loc = (await cl.get(f"/v1/jobs/{iki}/finds")).json()["finds"]["local"]
    assert loc["place"] == {"city": "Samsun", "district": "Testköy", "by": "job"} and loc["items"]
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT constraints ? 'place' FROM core.intents WHERE id = %s", (iki,)).fetchone()[0] is False

    baska = await _guest(client)                                     # baskasinin isi gorunmez
    assert (await baska.get(f"/v1/jobs/{ilk}/finds")).status_code == 404


async def test_home_covers_every_job(client, places):  # noqa: F811
    """Ana ekran onerileri tek ise yigilmaz: her isten once birer kart; onerisi olmayan is de soylenir."""
    cl = await _guest(client)
    isler = {}
    for m in ("Evimi boyatmak istiyorum", "Arabamı tamir ettirmek istiyorum", "Dükkanımı boyatmak istiyorum",
              "Bisikletimi satmak istiyorum", "Arabamı satmak istiyorum", "Ofisimi boyatmak istiyorum"):
        iid = (await cl.post("/v1/chat", json={"message": m, "new": True})).json()["intent_id"]
        await cl.post(f"/v1/jobs/{iid}/place", json={"city": "Samsun", "district": "Testköy"})
        isler[m] = iid
    r = (await cl.get("/v1/home/suggestions")).json()
    kart = sorted([*r["items"], *r["local"]], key=lambda x: x["n"])
    onerili = {x["for_id"] for x in kart}
    assert {isler["Evimi boyatmak istiyorum"], isler["Arabamı tamir ettirmek istiyorum"]} <= onerili    # en eski iki is de
    ilk = [x["for_id"] for x in kart][:len(onerili)]
    assert len(set(ilk)) == len(ilk)                                 # ikinci kart ancak herkes birer kart alinca
    assert len({x["title"] for x in kart}) == len(kart) <= 12
    bekleyen = {x["for_id"] for x in r.get("waiting", [])}
    assert not bekleyen & onerili and bekleyen | onerili == set(isler.values())


async def test_home_keeps_every_source(client, places, vitrin_bos):  # noqa: F811
    """Yayindaki kayit rehberdeki isletmenin yerini almaz; plan isine uyan kayit ve Arsiv'e dusen isin onerisi kaybolmaz."""
    cl = await _guest(client)      # her _guest ayni istemciye yeni oturum acar
    x = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        sahip = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (x,)).fetchone()[0]
        try:
            for ad, konu in (("Birinci Boya", "ev boya boyatmak"), ("İkinci Boya", "ev boya boyatmak"), ("Üçüncü Boya", "ev boya boyatmak"),
                             ("Deneme Sofrası", "iş yemeği restoran akşam yemeği")):
                c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, attributes)
                             VALUES (%s, 'listing', %s, 'public', 'active', %s)""",
                          (sahip, ad, json.dumps({"topic": konu, "side": "supply", "expires_at": "2030-01-01T00:00:00Z"})))
            cl = await _guest(client)
            iid = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
            await cl.post(f"/v1/jobs/{iid}/place", json={"city": "Samsun", "district": "Testköy"})
            once = (await cl.get("/v1/home/suggestions")).json()
            assert {"Birinci Boya", "İkinci Boya", "Üçüncü Boya"} <= {k["title"] for k in once["items"]}
            assert "Testköy Boya Badana" in {k["title"] for k in once["local"]}

            c.execute("SET session_replication_role = replica")      # updated_at tetikleyicisi calismasin
            c.execute("UPDATE core.intents SET updated_at = now() - interval '3 hours' WHERE id = %s", (iid,))
            c.execute("RESET session_replication_role")
            assert (await cl.get("/v1/home/suggestions")).json() == once

            cl = await _guest(client)
            await cl.post("/v1/chat", json={"message": "Bu akşam iş yemeği"})
            r = (await cl.get("/v1/home/suggestions")).json()
            assert "Deneme Sofrası" in {k["title"] for k in r["items"]}
        finally:
            c.execute("DELETE FROM core.nodes WHERE kind = 'listing' AND owner_id = %s", (sahip,))


def test_business_named_after_the_job_comes_first():
    """Kategorisi olmayan alt tur ustunden arar; adinda isin kendisi gecen isletme one gelir."""
    from app.places.search import _score
    from app.places.trades import Trade

    ust = Trade(key="ust", label="Üst", cats=("genel",), near=("yakin",), name_words=("usta",))
    row = lambda ad, cat: {"name": ad, "cats": [cat], "mobile": True, "phone": "+905", "conf": 0.5}  # noqa: E731
    assert _score(row("Lale Akvaryum", "genel"), ust, ("akvaryum",)) > _score(row("Genel Usta", "genel"), ust, ("akvaryum",))
    assert _score(row("Lale Akvaryum", "yakin"), ust) is None and _score(row("Lale Akvaryum", "yakin"), ust, ("akvaryum",))


@pytest.fixture
def galeri(places):
    """Rehberde, hicbir turun kaydinda adi gecmeyen kategoriler; tur kaydi deneme sonunda eski haline doner."""
    from app import catalog
    from app.agent import typeplaces
    from app.llm import client as llm
    from app.places import search

    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regclass('core.place_categories')").fetchone()[0]:
            pytest.skip("100 yuklu degil")
        src, once = c.execute("SELECT id, (SELECT attributes FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = 'otomobil')"
                              " FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'overture_places'").fetchone()
        for i in range(6):
            for ad, cat in (("Galeri", "deneme_oto_galeri"), ("Kiralama", "deneme_oto_kiralama")):
                c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, source_confidence,
                                                     city, district, attributes)
                             VALUES (%s,'provider',%s,'public','active','overture',%s,0.8,'Samsun','Testköy',%s)""",
                          (src, f"Testköy {ad} {i}", f"t-{ad}-{i}", json.dumps({"category": cat, "categories": [cat], "phone": f"+90532222{i}{len(ad)}00"})))
        c.execute("REFRESH MATERIALIZED VIEW core.place_categories")
        _refresh(c)
        yield c
        c.execute("UPDATE core.nodes SET attributes = %s WHERE owner_id IS NULL AND kind = 'type' AND name = 'otomobil'", (json.dumps(once),))
        c.execute("DELETE FROM core.nodes WHERE source = 'overture' AND source_ref LIKE 't-%'")
        c.execute("REFRESH MATERIALIZED VIEW core.place_categories")
        search.reset_cache()
        typeplaces._failed.clear()
        catalog.set_current(None)
        llm.set_provider(None)


async def test_model_maps_a_type_once_for_everyone(client, galeri):  # noqa: F811
    """Isletme kategorisi yazilmamis turde model rehberden secer; secim tur kaydina gecer, ikinci kisi icin sorulmaz."""
    from app.llm import client as llm
    from app.llm.fake import FakeProvider

    asked = []

    class Picker(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            r = await super().complete_json(system, user, purpose=purpose, **kw)
            if purpose != "type_places":
                return r
            asked.append(json.loads(user))
            r.text = json.dumps({"overture": ["deneme_oto_galeri", "uydurma_kategori"], "isletme_adi": "oto galeri",
                                 "isleme_gore": {"rent": {"overture": ["deneme_oto_kiralama"], "isletme_adi": "oto kiralama"}}})
            return r

    llm.set_provider(Picker())
    cl = await _guest(client)
    tur = "UPDATE core.intents SET constraints = constraints || '{\"type\": \"otomobil\"}' WHERE id = %s"   # kural tabanli model nesne adlandirmaz
    iid = (await cl.post("/v1/chat", json={"message": "Araba almak istiyorum"})).json()["intent_id"]
    galeri.execute(tur, (iid,))
    await cl.post(f"/v1/jobs/{iid}/place", json={"city": "Samsun", "district": "Testköy"})
    r = (await cl.get("/v1/home/suggestions")).json()
    assert r["local"] and all(x["title"].startswith("Testköy Galeri") and x["label"] == "oto galeri" for x in r["local"])
    assert len(asked) == 1 and "deneme_oto_galeri" in asked[0]["overture"] and "istiyorum" not in json.dumps(asked[0])

    iki = await _guest(client)
    iid = (await iki.post("/v1/chat", json={"message": "Araba kiralamak istiyorum"})).json()["intent_id"]
    galeri.execute(tur, (iid,))
    await iki.post(f"/v1/jobs/{iid}/place", json={"city": "Samsun", "district": "Testköy"})
    loc = (await iki.get(f"/v1/jobs/{iid}/finds")).json()["finds"]["local"]
    assert {x["label"] for x in loc["items"]} == {"oto kiralama"} and all("Kiralama" in x["name"] for x in loc["items"])
    assert len(asked) == 1

    # cekirdek denetler: rehberde olmayan kategori yazilmaz, var olan eslemeye dokunulmaz
    me = galeri.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
    with galeri.transaction():
        galeri.execute("SELECT set_config('app.owner_id', %s, true)", (str(me),))
        assert galeri.execute("SELECT core.type_set_places('otomobil', ARRAY['deneme_oto_kiralama'])").fetchone()[0] is False
    with pytest.raises(psycopg.errors.InvalidParameterValue), galeri.transaction():
        galeri.execute("SELECT set_config('app.owner_id', %s, true)", (str(me),))
        galeri.execute("SELECT core.type_set_places('konut', ARRAY['uydurma_kategori'])")


LOAD = pathlib.Path(__file__).parent.parent / "db" / "places" / "load_overture.sql"


@pytest.mark.skipif(not shutil.which("psql"), reason="psql yok")
def test_load_refuses_a_stale_file(tmp_path):
    """Eski ya da eksik dosya rehberi kucultmez; bilerek istenirse (kucult=1) kucultur."""
    def load(n, *extra):
        f = tmp_path / f"{n}.csv"
        with open(f, "w", newline="", encoding="utf-8") as h:
            w = csv.writer(h)
            w.writerow(["source_ref", "name", "city", "district", "lon", "lat", "confidence", "attributes"])
            w.writerows([f"y-{i}", f"Deneme {i}", "Testil", "Testyuk", 36, 41, 0.8, '{"categories": ["cafe"]}'] for i in range(n))
        r = subprocess.run(["psql", ADMIN, "-X", "-q", "-v", f"csv={f}", *extra, "-f", str(LOAD)],
                           capture_output=True, text=True, timeout=120)
        return r.returncode, r.stderr

    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regclass('core.place_areas')").fetchone()[0]:
            pytest.skip("004_places.sql yuklu degil")

        def active():
            return c.execute("""SELECT count(*) FROM core.nodes WHERE source = 'overture' AND city = 'Testil'
                                 AND status = 'active'""").fetchone()[0]
        try:
            code, err = load(3000)
            assert code == 0 and active() == 3000, err
            code, err = load(500)
            assert code != 0 and "bu CSV'de yok" in err and active() == 3000
            code, err = load(2900)          # olagan aylik eksilme gecer
            assert code == 0 and active() == 2900, err
            code, err = load(500, "-v", "kucult=1")
            assert code == 0 and active() == 500, err
        finally:
            c.execute("DELETE FROM core.nodes WHERE source = 'overture' AND city = 'Testil'")
            _refresh(c)
