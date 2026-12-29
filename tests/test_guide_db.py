"""Rehberdeki isletme penceresi (103, Anayasa 13.18): bilgi, ustlenme, gizleme, istenen isletmeyle is, tamamlanan isten puan.

Gercek PostgreSQL 18 ister: N3_TEST_ADMIN_URL tanimli degilse atlanir (bkz. test_flow_db.py).
"""
import json
import re
from datetime import date, timedelta
from urllib.parse import unquote

import httpx
import psycopg
import pytest

from app import actions
from app.places import ask
from tests.test_flow_db import ADMIN
from tests.test_phone_db import _code, _guest, _me, _phone, client  # noqa: F401
from tests.test_phone_db import _client  # noqa: F401
from tests.test_places_db import _to_pick_at, places  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _q(sql, *args):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


async def _verify(cl, phone=None):
    """Oturumun telefonunu dogrular; ardindan gelen kodlar beklemesin diye kod kayitlari eskitilir."""
    phone = phone or _phone()
    r = await cl.post("/v1/phone/start", json={"phone": phone})
    assert r.status_code == 200, r.text
    r = await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})
    assert r.json()["status"] == "linked", r.text
    return phone


def _numarasi(node, phone):
    e164 = "+90" + phone[1:] if phone else None
    _q("UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s",
       json.dumps({"phone": e164, "phone_mobile": bool(phone and phone.startswith("05"))}), node)


async def _view(cl, node, tur=None):
    r = await cl.get(f"/v1/guide/{node}", params={"tur": tur} if tur else None)
    assert r.status_code == 200, r.text
    return r.json()["place"]


async def test_window_is_open_to_first_time_visitor(client, places):  # noqa: F811
    client.cookies.clear()
    p = await _view(client, places["t-1"])
    assert p["name"] == "Testköy Boya Badana" and p["tel"] and p["map"]
    assert p["starts"] and all(s["label"] and s["result"] and "Testköy" in s["text"] for s in p["starts"])
    assert p["claim"] == "none" and p["claimable"] and p["reviews"] is None
    assert (await client.get("/v1/guide/00000000-0000-0000-0000-000000000000")).status_code == 404


async def test_claim_needs_phone_then_same_number_is_enough(client, places):  # noqa: F811
    cl, node = client, places["t-1"]
    await _guest(cl)
    r = await cl.post(f"/v1/guide/{node}/claim", json={})
    assert r.status_code == 403 and r.headers["X-N3-Need"] == "phone"
    num = await _verify(cl)
    _numarasi(node, num)
    p_tur = (await _view(cl, node, "boya"))["type"]
    r = await cl.post(f"/v1/guide/{node}/claim", json={"tur": p_tur})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    job = r.json()["job"]
    # sayfa kurulumu bilinenlerle dolu gelir; telefon ve adres acilmis sayilmaz
    b = (await cl.get(f"/v1/jobs/{job}/booking")).json()
    s = b["setup"]
    assert s["business_name"] == "Testköy Boya Badana" and s["place"]["district"] == "Testköy"
    assert s["contact"]["phone"].endswith(num[-7:]) and s["contact"]["show_phone"] is False
    p = await _view(cl, node)
    assert p["claim"] == "mine" and p["job"] == job
    assert s["business_type"] == p_tur
    assert (await cl.get(f"/v1/jobs/{job}/booking")).json()["guide"] == {"id": node, "name": "Testköy Boya Badana", "hidden": False}
    # ikinci kez basmak ayni isi verir
    assert (await cl.post(f"/v1/guide/{node}/claim", json={})).json()["job"] == job
    # baskasi alamaz, kimde oldugunu da goremez
    await _guest(cl)
    p = await _view(cl, node)
    assert p["claim"] == "other" and "job" not in p
    await _verify(cl)
    assert (await cl.post(f"/v1/guide/{node}/claim", json={"way": "review"})).status_code == 409


async def test_claim_by_code_to_the_listed_number(client, places):  # noqa: F811
    cl, node = client, places["t-1"]
    dukkan = _phone()
    _numarasi(node, dukkan)
    await _guest(cl)
    await _verify(cl)
    r = (await cl.post(f"/v1/guide/{node}/claim", json={})).json()
    assert r["status"] == "choose" and r["sms"].endswith(dukkan[-2:]) and dukkan[1:] not in json.dumps(r)
    # kod girilmeden kanit yok
    assert (await cl.post(f"/v1/guide/{node}/claim", json={"way": "code"})).status_code == 410
    r = (await cl.post(f"/v1/guide/{node}/claim", json={"way": "sms"})).json()
    assert r["status"] == "code", r
    to, text = cl.sms.sent[-1]
    assert to == "+90" + dukkan[1:] and text.isascii()
    code = re.search(r"kod: (\d{6})", text).group(1)
    r = await cl.post("/v1/phone/verify", json={"code": code})
    assert r.json()["status"] == "place", r.text
    # bu kod hesaba giris anahtari degildir
    assert (await cl.post("/v1/phone/switch", json={"merge": False})).status_code == 410
    # kanit yalniz o isletme icindir
    _numarasi(places["t-4"], dukkan)
    assert (await cl.post(f"/v1/guide/{places['t-4']}/claim", json={"way": "code"})).status_code == 410
    r = await cl.post(f"/v1/guide/{node}/claim", json={"way": "code"})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text


async def test_claim_by_team_review(client, places):  # noqa: F811
    cl, node = client, places["t-2"]      # sabit hat: kod gidemez
    await _guest(cl)
    await _verify(cl)
    r = (await cl.post(f"/v1/guide/{node}/claim", json={"way": "sms"})).json()
    assert r["status"] == "choose" and r["sms"] is None
    r = (await cl.post(f"/v1/guide/{node}/claim", json={"way": "review"})).json()
    assert r["status"] == "asked" and len(r["ref"]) == 6
    assert (await _view(cl, node))["claim"] == "asked"
    basvuran = dict(cl.cookies)

    await _guest(cl)
    await _verify(cl)
    who = _q("SELECT owner_id FROM core.auth_tokens WHERE token_type = 'session' ORDER BY created_at DESC LIMIT 1")[0][0]
    _q("SELECT core.admin_grant(%s, '{trust}')", who)
    c = next(x for x in (await cl.get("/v1/admin")).json()["claims"] if x["place_id"] == node)
    assert c["ref"] == r["ref"] and c["status"] == "proposed" and c["phone"]
    assert (await cl.post(f"/v1/admin/claims/{c['id']}", json={"action": "accept", "reason": "x"})).status_code == 422
    ok = await cl.post(f"/v1/admin/claims/{c['id']}", json={"action": "accept", "reason": "Numara arandı, kod doğru"})
    assert ok.status_code == 200, ok.text
    assert _q("SELECT count(*) FROM core.admin_log WHERE action = 'claim.accept' AND target_id = %s", node)[0][0] == 1

    cl.cookies.clear()
    cl.cookies.update(basvuran)
    assert (await _view(cl, node))["claim"] == "mine"
    assert (await cl.post(f"/v1/guide/{node}/claim", json={})).json()["job"]


async def test_app_role_cannot_write_claim(places):  # noqa: F811
    with psycopg.connect(ADMIN) as c:
        me = c.execute("SELECT id FROM core.nodes WHERE kind = 'person' LIMIT 1").fetchone()
        if not me:
            pytest.skip("kisi yok")
        c.execute("SET LOCAL ROLE n3_app")
        c.execute("SELECT set_config('app.owner_id', %s, true)", (str(me[0]),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("INSERT INTO core.edges (owner_id, source_id, target_id, role, status) VALUES (%s,%s,%s,'runs_place','active')",
                      (me[0], me[0], places["t-1"]))


async def test_claim_hidden_and_rating_survive_a_new_release(client, places):  # noqa: F811
    """Rehber yenilenince (101) ad ve telefon degisir; ustlenme, gizleme ve puan yerinde kalir."""
    cl, node = client, places["t-1"]
    await _guest(cl)
    _numarasi(node, await _verify(cl))
    await cl.post(f"/v1/guide/{node}/claim", json={})
    assert (await cl.post(f"/v1/guide/{node}/hidden", json={"hidden": True})).status_code == 200
    with psycopg.connect(ADMIN, autocommit=True) as c:       # yukleyicinin yaptigi: ayni kimlik, yeni alanlar
        c.execute("""UPDATE core.nodes SET name = 'Testköy Boya (yeni)', attributes = '{"category": "painting", "categories": ["painting"]}',
                            status = 'active', visibility = 'public' WHERE id = %s""", (node,))
    p = await _view(cl, node)
    assert p["claim"] == "mine" and p["hidden"] is True and p["name"] == "Testköy Boya (yeni)"
    page = (await cl.get("/samsun/boya")).text
    assert "Testköy Boya (yeni)" not in page and "Uzak Boyacı" in page
    # gizliyken baskasi goremez
    await _guest(cl)
    assert (await cl.get(f"/v1/guide/{node}")).status_code == 404
    assert (await cl.post(f"/v1/guide/{node}/hidden", json={"hidden": False})).status_code in (403, 404)


async def test_wanted_place_comes_first(client, places):  # noqa: F811
    cl = client
    await _guest(cl)
    await _verify(cl)
    iid = await _to_pick_at(cl, "Evimi boyatmak istiyorum", "Samsun", "testköy")
    r = await cl.post(f"/v1/jobs/{iid}/wanted", json={"place": places["t-5"]})      # listede olmayan uzak isletme
    assert r.status_code == 200, r.text
    items = (await cl.get(f"/v1/jobs/{iid}/match")).json()["local"]["items"]
    assert items[0]["node_id"] == places["t-5"] and items[0]["wanted"] and not any(x.get("wanted") for x in items[1:])
    r = await cl.post(f"/v1/intents/{iid}/providers", json={"places": [places["t-5"]]})
    assert r.status_code == 200, r.text
    await _guest(cl)
    assert (await cl.post(f"/v1/jobs/{iid}/wanted", json={"place": places["t-5"]})).status_code == 404


async def test_several_places_are_asked_together(client, places):  # noqa: F811
    """Giris sayfasinda birlikte isaretlenen isletmelerin hepsi listenin basinda ve secili gelir; kalkan isletme isi durdurmaz."""
    cl = client
    await _guest(cl)
    await _verify(cl)
    iid = await _to_pick_at(cl, "Evimi boyatmak istiyorum", "Samsun", "testköy")
    r = await cl.post(f"/v1/jobs/{iid}/wanted", json={"place": places["t-5"], "more": [places["t-1"], places["t-5"]]})
    assert r.status_code == 200 and r.json()["count"] == 2, r.text
    items = (await cl.get(f"/v1/jobs/{iid}/match")).json()["local"]["items"]
    assert [x["node_id"] for x in items if x.get("wanted")] == [places["t-5"], places["t-1"]] == [x["node_id"] for x in items[:2]]
    assert len({x["node_id"] for x in items}) == len(items)
    cok = {"place": places["t-5"], "more": [places[f"t-{i}"] for i in (1, 2, 3, 4, 6)]}
    assert (await cl.post(f"/v1/jobs/{iid}/wanted", json=cok)).status_code == 422
    yok = {"place": places["t-1"], "more": ["00000000-0000-0000-0000-000000000000"]}
    assert (await cl.post(f"/v1/jobs/{iid}/wanted", json=yok)).status_code == 404


async def test_window_shows_what_to_ask_and_job_carries_it(client, places):  # noqa: F811
    """13.18 g: turunde sik sunulanlar isaretlenir; hazir mesaja ve yalniz o isletmenin teklif baglantisina yazilir."""
    cl = client
    await _guest(cl)
    await _verify(cl)
    v = await _view(cl, places["t-1"])
    assert v["items"] and "own" not in v                             # isletmenin listesi degil, turunun yayginlari
    iki = [x["name"] for x in v["items"][:2]]
    iid = await _to_pick_at(cl, "Evimi boyatmak istiyorum", "Samsun", "testköy")
    r = await cl.post(f"/v1/jobs/{iid}/wanted", json={"place": places["t-1"], "ask": {"items": iki[:1], "day": str(date.today())}})
    assert r.status_code == 200, r.text                              # yer ayirtilmayan iste gun sorusu duser
    yol = f"/v1/jobs/{iid}/places/{places['t-1']}"
    p = (await cl.get(yol)).json()["place"]
    assert p["ask"] == {"items": iki[:1]} and p["options"]["when"] is None and p["claim"] == "none" and p["page"] is None
    p = (await cl.post(yol + "/ask", json={"items": iki})).json()["place"]
    assert f"İstediğim: {', '.join(iki)}" in unquote(p["wa_link"])
    assert (await cl.post(yol + "/ask", json={"items": ["Bedava altın"]})).status_code == 422      # serbest metin giremez
    links = (await cl.post(f"/v1/intents/{iid}/providers", json={"places": [places["t-1"], places["t-2"]]})).json()["links"]
    metin = {}
    for x in links:
        token = re.search(r"/q/([\w-]+)", unquote(x.get("link") or x["wa_link"])).group(1)
        metin[x["name"]] = (await cl.get(f"/q/{token}")).json()["card"]["components"][0]["text"]
    assert iki[1] in metin["Testköy Boya Badana"] and all(iki[1] not in m for k, m in metin.items() if k != "Testköy Boya Badana")
    with psycopg.connect(ADMIN, autocommit=True) as c:               # ozel nitelikli iste secenek de secim de yok
        c.execute("UPDATE core.intents SET constraints = constraints || '{\"sensitive_flag\": true}' WHERE id = %s", (iid,))
    p = (await cl.get(yol)).json()["place"]
    assert "options" not in p and iki[0] not in unquote(p["wa_link"])
    assert (await cl.post(yol + "/ask", json={"items": iki})).status_code == 409
    await _guest(cl)
    assert (await cl.post(yol + "/ask", json={"items": iki})).status_code == 404


async def test_day_question_follows_the_action(client, places):  # noqa: F811
    """Gun sorusunun bicimi islem sozlugunden: randevuda gun + gunun bolumu, kiralamada ilk gun + kac gun."""
    cl = client
    await _guest(cl)
    iid = await _to_pick_at(cl, "Evimi boyatmak istiyorum", "Samsun", "testköy")
    yol = f"/v1/jobs/{iid}/places/{places['t-1']}"
    gun = str(ask.today() + timedelta(days=3))
    for islem, ek, bek in (("booking", {"part": "morning"}, "sabah"), ("rent", {"days": 3}, "3 gün")):
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("""UPDATE core.intents SET kind = %s, constraints = constraints || jsonb_build_object('route', %s::text) WHERE id = %s""", (islem, islem, iid))
        p = (await cl.get(yol)).json()["place"]
        assert p["options"]["when"]["hold"] == actions.hold(islem)
        r = await cl.post(yol + "/ask", json={"items": [], "day": gun, **ek})
        assert r.status_code == 200, r.text
        assert re.search("Ne zaman: .*" + bek, unquote(r.json()["place"]["wa_link"]))
    assert (await cl.post(yol + "/ask", json={"day": "2020-01-01"})).status_code == 422


async def test_type_without_sentence_still_offers_choices(client, places):  # noqa: F811
    """Adi cumlede okunmayan turde ("Tırnak / manikür") islem dugmesi yoktur; urun, hizmet ve gun yine secilir."""
    from app import directory

    t = next(x for x in directory.page_types() if x.cats and "booking" in x.capabilities and not directory.sentences(x))
    _q("UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s", json.dumps({"category": t.cats[0], "categories": [t.cats[0]]}), places["t-1"])
    v = await _view(client, places["t-1"], t.key)
    assert v["type"] == t.key and not v["starts"] and v["items"] and v["when"]["hold"] == "slot"


def test_offer_lists_are_valid():
    """Tohumdaki listeler: her giris turunun bir listesi vardir, adlar kisa ve tekrarsizdir."""
    from app import directory

    for t in directory.page_types():
        if t.cats:
            names = [x["name"] for x in ask.usual(t, {"category": t.cats[0], "cats": []})["items"]]
            assert names and len(set(names)) == len(names) and max(map(len, names)) <= 60, t.key


async def _finish(cl, node, *, provider_ok=True, usta=None):
    """Rehberden secilen isletmeyle bir isi sonuna kadar goturur; iki taraf da onaylar."""
    iid = await _to_pick_at(cl, "Evimi boyatmak istiyorum" if provider_ok else "Bahçe duvarına boya badana lazım", "Samsun", "testköy")
    r = await cl.post(f"/v1/intents/{iid}/providers", json={"places": [node]})
    assert r.status_code == 200, r.text
    x = r.json()["links"][0]
    token = re.search(r"/q/([\w-]+)", unquote(x.get("link") or x["wa_link"])).group(1)
    async with usta or httpx.AsyncClient(transport=cl._transport, base_url="https://test") as usta:
        card = (await usta.get(f"/q/{token}")).json()["card"]
        r = await usta.post(f"/q/{token}", json={"card_id": card["card_id"], "answers": {"price": {"value": 1500}, "when": {"value": "today"}}})
        assert r.status_code == 200, r.text
        card = (await cl.get(f"/v1/intents/{iid}/quotes")).json()["card"]
        qid = next(c for c in card["components"] if c["type"] == "comparison")["quotes"][0]["id"]
        r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                     "answers": {"pick": {"value": qid}, "ack": {"value": True}}})
        assert r.status_code == 200, r.text
        m = r.json()["result"]["link"].rsplit("/q/", 1)[1]
        if not provider_ok:
            return iid
        for step in ("agree", "done"):
            if step == "done":
                assert (await cl.post(f"/v1/jobs/{iid}/steps/done")).status_code == 200
            r = await usta.post(f"/q/{m}/step", json={"step": step, "decision": "confirm"})
            assert r.status_code == 200, r.text
    return iid


async def test_rating_comes_only_from_a_finished_job(client, places):  # noqa: F811
    cl, node = client, places["t-1"]
    await _guest(cl)
    await _verify(cl)
    acik = await _finish(cl, node, provider_ok=False)
    body = lambda i, n=5: {"source": "match", "source_id": i, "rating": n, "note": "Temiz çalıştı"}  # noqa: E731
    assert (await cl.post("/v1/reviews", json=body(acik))).status_code == 404       # is bitmedi

    iid = await _finish(cl, node)
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["review"] == {"name": "Testköy Boya Badana", "done": False, "can": True}
    r = await cl.post("/v1/reviews", json=body(iid, 4))
    assert r.status_code == 200, r.text
    assert (await cl.post("/v1/reviews", json=body(iid))).status_code == 409
    d = (await cl.get(f"/v1/jobs/{iid}")).json()
    assert d["review"]["done"] is True and d["review"]["can"] is False
    # ayni kisi ayni isletmeye ikinci isten de puan veremez
    assert (await cl.post("/v1/reviews", json=body(await _finish(cl, node)))).status_code == 409

    cl.cookies.clear()
    p = await _view(cl, node)
    assert p["reviews"]["avg"] == 4.0 and p["reviews"]["count"] == 1 and p["reviews"]["items"][0]["note"] == "Temiz çalıştı"
    assert "★" in (await cl.get("/samsun/testkoy/boya")).text or "★" in (await cl.get("/samsun/boya")).text

    # isletmenin sahibi: yanitlar, kendine puan veremez
    await _guest(cl)
    _numarasi(node, await _verify(cl))
    assert (await cl.post(f"/v1/guide/{node}/claim", json={})).json()["status"] == "active"
    rid = _q("SELECT id FROM core.reviews WHERE listing_id = %s", node)[0][0]
    assert (await cl.post(f"/v1/reviews/{rid}/reply", json={"reply": "Teşekkürler"})).status_code == 200
    r = await cl.post("/v1/reports", json={"target_kind": "review", "target_id": str(rid), "reason": "fake"})
    assert r.status_code == 200, r.text
    r = await cl.post("/v1/reviews", json=body(await _finish(cl, node)))
    assert r.status_code == 403 and "Kendi" in r.json()["detail"]
    p = await _view(cl, node)
    assert p["reviews"]["items"][0]["reply"] == "Teşekkürler" and p["inbox"][0]["id"] == str(rid)


async def test_rating_needs_a_verified_phone(client, places, monkeypatch):  # noqa: F811
    from app.config import get_settings
    monkeypatch.setenv("N3_DEV_ALLOW_UNVERIFIED_L2", "true")     # teklif adimi misafirle denenir; puan yine telefon ister
    get_settings.cache_clear()
    cl = client
    await _guest(cl)
    iid = await _finish(cl, places["t-1"])
    r = await cl.post("/v1/reviews", json={"source": "match", "source_id": iid, "rating": 5})
    assert r.status_code == 403 and r.headers["X-N3-Need"] == "phone"


async def test_empty_page_is_where_the_first_record_starts(client, places):  # noqa: F811
    """Hic kaydi olmayan ilce sayfasi: turun butun islemleri iki tarafta, sonucuyla durur ve en yakin isletmeler
    gorunur; dizine ilk kayitla girer."""
    from app import actions, catalog, directory, equation
    from app.db.pool import anon_tx
    from app.places.tr import IL

    ne = {k: directory.part(k) for k in ("boya", "arsa")}
    yon = lambda t: {x for x in ("Arıyorsan", "Sunuyorsan") if f"<h2>{x}</h2>" in t}      # noqa: E731
    isler = lambda t: set(re.findall(r'data-start="[^"]+" data-journey="([^"]+)"[^>]*>[^<]+</a> <small[^>]*>= [^<]+<', t))      # noqa: E731

    def beklenen(k: str, sayfa: bool) -> set:     # turun butun islemleri, her biri sonucuyla
        return {*directory.sentences(catalog.get(k)), *(x["key"] for x in equation.journeys({}) if sayfa and actions.is_setup(x["key"]))}

    t = (await client.get(f"/samsun/terme/{ne['boya']}")).text
    assert "noindex, follow" in t and "ilk işi sen başlat" in t and yon(t) == {"Arıyorsan", "Sunuyorsan"} and isler(t) == beklenen("boya", True)
    assert "En yakındaki işletmeler" in t and "data-place=" in t and "Terme bölgesindeki" in t
    il = next(directory.part(c) for c in IL.values() if c != "Samsun")
    t = (await client.get(f"/{il}/{ne['arsa']}")).text
    assert yon(t) == {"Arıyorsan", "Sunuyorsan"} and isler(t) == beklenen("arsa", False)
    # Isletmesi olan yerde: ilk kayit cagrisi yok; satirda hemen yapilabilecekler var
    _q("REFRESH MATERIALIZED VIEW core.place_pages")
    ad, ilce = _q("SELECT name, district FROM core.nodes WHERE id = %s", places["t-1"])[0]
    async with anon_tx() as conn:
        d = await directory.page_data(conn, "Samsun", ilce, catalog.get("boya"))
        su_an = await directory.city_data(conn, "Samsun")
    h = directory.render(d)
    assert ad in h and "ilk işi" not in h and not d["near"] and "g-go" in h and "g-pick" in h and "Üzerine al" in h and "/maps/search/" in h
    assert any(x["href"] == directory.path("Samsun", None, "boya") and x["n"] >= 1 for x in su_an["works"])
    assert "işletmesi olan işler" in directory.render_city("Samsun", su_an)
    talep = {"name": "Ev boyanacak", "path": "/is/x", "side": "demand", "district": None, "facts": []}
    assert "şu an 2 boyacı talebi yayında" in directory.render({**d, "posts": [talep, talep]})      # sayi yalniz yayindaki talepten
    assert "talebi yayında" not in directory.render({**d, "posts": [{**talep, "side": "supply"}]})
