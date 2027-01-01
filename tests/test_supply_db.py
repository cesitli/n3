"""Tedarikci katalogu uctan uca (116): baglanti gizli kalir, urunler onaydan sonra ilan olur, stok ve fiyat
dosyayi izler, supheli degisiklik saticiyi bekler, siparis tedarikciye iletilir, is kapaninca her sey yayindan kalkar."""
import asyncio
import json
import io
from uuid import uuid4

import psycopg
import pytest
from PIL import Image

from app.supply import feed, worker
from tests.test_booking_db import _as, _new_guest
from tests.test_flow_db import ADMIN, client as _client  # noqa: F401
from tests.test_order_address_db import _q
from tests.test_seller_orders_db import _buy, _do, _seller, client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")

ANAHTAR = f"gizli-anahtar-{uuid4().hex}"


def _resim(renk) -> bytes:
    b = io.BytesIO()
    Image.new("RGBA", (1600, 1200), renk).save(b, "PNG")
    return b.getvalue()


class Tedarikci:
    """Deneme tedarikcisi: urunleri testin degistirdigi bir dosya ve resimler."""

    def __init__(self, n: int = 6):
        self.rows = {f"K{i}": {"name": f"Pamuklu tişört model {i}", "cat": "Giyim > Tişört", "buy": 100 + i, "stock": 20} for i in range(n)}
        self.down, self.images = False, 0
        self.url = f"https://bayi.ornek-tedarik.com/export.xml?key={ANAHTAR}&no={uuid4().hex}"

    def xml(self) -> bytes:
        out = "".join(f"""<Urun><StokKodu>{k}</StokKodu><UrunAdi>{r['name']}</UrunAdi><Kategori>{r['cat'].replace('>', '&gt;')}</Kategori>
            <AlisFiyati>{r['buy']},00</AlisFiyati><ParaBirimi>TL</ParaBirimi><Stok>{r['stock']}</Stok><Resim1>https://bayi.ornek-tedarik.com/{k}.png</Resim1>
            <Barkod>{r.get('gtin', 'HS' + k)}</Barkod><Aciklama><![CDATA[<p>{r.get('desc', 'Yumuşak dokulu.')}</p>]]></Aciklama></Urun>""" for k, r in self.rows.items())
        return f"<Urunler>{out}</Urunler>".encode()

    async def fetch(self, url, limit=feed.MAX_FILE, timeout=90.0) -> bytes:
        if self.down:
            raise feed.FeedError("Tedarikçinin sitesi cevap vermedi.")
        if url.endswith(".png"):
            self.images += 1
            return _resim((hash(url) % 255, 90, 120, 255))
        assert ANAHTAR in url
        return self.xml()


@pytest.fixture
def ted(monkeypatch):
    t = Tedarikci()
    monkeypatch.setattr(feed, "fetch", t.fetch)
    yield t
    # Yayinda kalan urunler ayni veritabaninda sonra kosan aramalara karismasin ("siyah telefon" -> bu testin kiliflari)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.nodes SET status = 'archived' WHERE source = 'supply' AND status = 'active'")


async def _bekle(cl, iid) -> dict:
    """Arka plandaki okuma ya da yazma bitsin."""
    for _ in range(200):
        if worker._running:
            await asyncio.gather(*worker._running)
        r = await cl.get(f"/v1/jobs/{iid}/supply")
        assert r.status_code == 200, r.text
        if not r.json()["busy"]:
            return r.json()
        await asyncio.sleep(0.05)
    raise AssertionError("katalog bitmedi")


async def _yayinla(cl, iid, v, status=200, **more) -> dict:
    body = {"categories": {c["name"]: c["type"] for c in v["categories"]}, "rule": {"percent": 40, "round_to": 5}, "ship_days": 3,
            "delivery": [{"kind": "cargo", "fee_try": 90}], "publish": True, "consent": True, **more}
    r = await cl.post(f"/v1/jobs/{iid}/supply", json=body)
    assert r.status_code == status, r.text
    return await _bekle(cl, iid) if status == 200 else r.json()


async def _ac(cl, ted) -> tuple[str, str]:
    biz = await _new_guest(cl)
    r = await cl.post("/v1/chat", json={"message": f"tedarikçimin ürünleri: {ted.url}"})
    assert r.status_code == 200, r.text
    return biz, r.json()["intent_id"]


async def _katalog(cl, ted) -> tuple[str, str, dict]:
    """Yayinda bir katalog: (oturum, is, gorunum)."""
    biz, iid = await _ac(cl, ted)
    v = await _bekle(cl, iid)
    await _seller(cl)
    owner = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
    _q("UPDATE core.sellers SET live = draft, draft = NULL, status = 'active' WHERE owner_id = %s", owner)
    return biz, iid, await _yayinla(cl, iid, v)


def _ilanlar(iid) -> dict[str, dict]:
    return {a["supply"]["sku"]: {"id": str(i), "status": s, **a} for i, s, a in
            _q("SELECT id, status, attributes FROM core.nodes WHERE source = 'supply' AND attributes #>> '{supply,job}' = %s", iid)}


async def _oku(cl, iid) -> dict:
    assert (await cl.post(f"/v1/jobs/{iid}/supply/read")).status_code == 200
    return await _bekle(cl, iid)


async def test_catalog_setup_and_publish(client, ted):  # noqa: F811
    cl = client
    _, iid = await _ac(cl, ted)
    v = await _bekle(cl, iid)
    assert v["state"] == "setup" and v["count"] == 6 and v["host"] == "bayi.ornek-tedarik.com" and v["error"] is None
    assert [c["name"] for c in v["categories"]] == ["Giyim > Tişört"] and v["categories"][0]["type"]
    assert v["samples"][0]["price"] > v["samples"][0]["buy"]
    # anahtar yalniz sifreli yerde: ekranda, iste, olaylarda, ayarda yok
    assert ANAHTAR not in str(v)
    for t in ("intents", "events", "llm_calls"):
        assert _q(f"SELECT count(*) FROM core.{t} x WHERE x::text LIKE %s", f"%{ANAHTAR}%")[0][0] == 0
    assert _q("SELECT count(*) FROM core.supply_feeds WHERE config::text || stats::text LIKE %s", f"%{ANAHTAR}%")[0][0] == 0
    # satici dogrulanmadan, izin onaylanmadan yayin yok
    await _yayinla(cl, iid, v, 422, consent=False)
    await _yayinla(cl, iid, v, 409)
    assert not _ilanlar(iid)
    # ayni baglanti ikinci hesapta acilmaz; baskasi katalogu goremez
    await _new_guest(cl)
    assert (await cl.get(f"/v1/jobs/{iid}/supply")).status_code == 404
    r = await cl.post("/v1/chat", json={"message": ted.url})
    x = (await cl.get(f"/v1/jobs/{r.json()['intent_id']}/supply")).json()
    assert x["state"] == "empty" and "başka bir hesapta" in x["error"]


async def test_categories_get_their_type_while_reading(client, ted, monkeypatch):  # noqa: F811
    """Kategori sitedeki ture kendiliginden duser; yalniz yeni kategori yeniden sorulur, modele urun ve baglanti gitmez."""
    from app import catalog
    from app.db.pool import anon_tx
    from app.llm import client as llm
    from app.llm.base import LLMResult

    class Esleyen:
        name, tier, sorulan = "deneme", 1, []

        async def complete_json(self, system, user, *, purpose, **kw):
            c = json.loads(user)
            self.sorulan.append(user)
            to = {"Küpe": "Takı", "Kılıf": "Telefon aks"}
            pick = lambda k: next((t for t in c["turler"] for w, ad in to.items() if w in k and ad in t), c["turler"][0])  # noqa: E731
            return LLMResult(text=json.dumps({"esleme": {str(n): pick(k) for n, k in enumerate(c["kategoriler"])}}), provider=self.name, model="d")
    for n, cat in enumerate(["Küpe", "Telefon Kılıfı", "Kampanya"]):
        ted.rows[f"K{n}"]["cat"] = cat
    cl = client
    monkeypatch.setattr(catalog, "_current", catalog.current())            # deneme bitince bellekteki katalog geri gelir
    async with anon_tx() as conn:
        await catalog.refresh(conn)                                        # turler veritabanindan (117)
    llm.set_provider(a := Esleyen())
    try:
        _, iid = await _ac(cl, ted)
        v = await _bekle(cl, iid)
        ad = {t["id"]: t["label"] for t in v["types"]}
        tur = {c["name"]: ad[c["type"]] for c in v["categories"]}
        assert tur["Küpe"].startswith("Takı") and tur["Telefon Kılıfı"].startswith("Telefon aks") and tur["Kampanya"] == v["types"][0]["label"]
        assert not any(c["on"] for c in v["categories"])                 # hicbir sey kendiliginden satisa secilmez
        assert len(a.sorulan) == 1 and ANAHTAR not in a.sorulan[0] and "model 3" not in a.sorulan[0] and "bayi.ornek" not in a.sorulan[0]
        assert [s["status"] for s in (await cl.get(f"/v1/jobs/{iid}")).json()["plan"]][:2] == ["done", "now"]
        # 117 oncesi okunmus kurulum: ekran acilinca bir kez eslenir, genel turde kalmis taslak da duzelir
        genel = v["types"][0]["id"]
        _q("UPDATE core.supply_feeds SET stats = stats - 'types', config = config || %s::jsonb WHERE intent_id = %s", json.dumps({"categories": {"Küpe": genel}}), iid)
        v = await _bekle(cl, iid)
        assert next(c for c in v["categories"] if c["name"] == "Küpe") == {"name": "Küpe", "count": 1, "type": next(k for k, x in ad.items() if x.startswith("Takı")), "on": True, "percent": None}
        n = len(a.sorulan)
        await _bekle(cl, iid)
        assert len(a.sorulan) == n
    finally:
        llm.set_provider(None)


async def test_two_suppliers_never_mix(client, ted):  # noqa: F811
    """Yayindaki kataloga baska tedarikcinin baglantisi yazilamaz; ayni stok kodu iki katalogda iki ayri ilandir."""
    cl = client
    _, iid, v = await _katalog(cl, ted)
    r = await cl.post(f"/v1/jobs/{iid}/supply/links", json={"links": f"https://baska-bayi.com/urun.xml?key={ANAHTAR}"})
    assert r.status_code == 409 and "ayrı bir katalog" in r.json()["detail"] and ANAHTAR not in r.text
    assert (await _bekle(cl, iid))["host"] == "bayi.ornek-tedarik.com"
    for n, x in enumerate(ted.rows.values()):
        x["name"] = f"Cam bardak {n} numara"                              # kod ayni, urun baska
    r = await cl.post("/v1/chat", json={"message": f"https://baska-bayi.com/urun.xml?key={ANAHTAR}&no={uuid4().hex}"})
    iki = r.json()["intent_id"]
    assert iki != iid
    w = await _bekle(cl, iki)
    ted.rows["K0"]["buy"] = 111                                            # ayni kod, ikinci dosyada baska fiyat
    await _yayinla(cl, iki, w)
    a, b = _ilanlar(iid), _ilanlar(iki)
    assert set(a) == set(b) and not {x["id"] for x in a.values()} & {x["id"] for x in b.values()}
    once = {k: x["product"] for k, x in _ilanlar(iid).items()}
    await _oku(cl, iki)
    assert {k: x["product"] for k, x in _ilanlar(iid).items()} == once


class Ikinci(Tedarikci):
    """Ikinci tedarikci: kendi adresi, kendi stok kodlari."""

    def __init__(self, rows: dict):
        super().__init__(0)
        self.rows, self.url = rows, f"https://oteki-toptan.com/export.xml?key={ANAHTAR}&no={uuid4().hex}"


async def _ikinci(cl, monkeypatch, ted, rows) -> tuple[str, "Ikinci", dict]:
    """Ayni saticinin ikinci tedarikcisi, yayinda."""
    iki = Ikinci(rows)

    async def fetch(url, *a, **k):
        return await (iki if "oteki-toptan" in url else ted).fetch(url, *a, **k)
    monkeypatch.setattr(feed, "fetch", fetch)
    iid = (await cl.post("/v1/chat", json={"message": iki.url})).json()["intent_id"]
    return iid, iki, await _yayinla(cl, iid, await _bekle(cl, iid))


BARKOD = "4006381333931"


async def test_suppliers_own_code_is_not_a_barcode(client, ted, monkeypatch):  # noqa: F811
    """Tedarikci barkod alanina kendi kodunu yaziyorsa (supply_services.json own_codes) denetim hanesi tutsa da barkod sayilmaz."""
    from app.supply import gates

    cl = client
    ted.rows["K0"]["gtin"] = BARKOD
    _, iid, _ = await _katalog(cl, ted)
    assert _ilanlar(iid)["K0"]["gtin"] == BARKOD
    monkeypatch.setattr(gates, "own_codes", lambda host: host == "bayi.ornek-tedarik.com")
    await _oku(cl, iid)
    assert "gtin" not in _ilanlar(iid)["K0"] and not _q("SELECT count(*) FROM core.supply_sources WHERE listing_id = %s AND gtin IS NOT NULL", _ilanlar(iid)["K0"]["id"])[0][0]
    await _ikinci(cl, monkeypatch, ted, {"T9": {"name": "Bambaşka bir ürün", "cat": "Kadın", "buy": 50, "stock": 9, "gtin": BARKOD}})
    assert len(_ilanlar(iid)) == 6                                                                  # ayni kodu tasiyan baska urun birlesmez


async def test_same_barcode_is_one_listing_with_its_suppliers(client, ted, monkeypatch):  # noqa: F811
    """13.19 k: ayni barkod tek ilandir; stogu olan en ucuz tedarikci satar, sayfa ayni kalir, siparis satana gider."""
    cl = client
    ted.rows["K0"]["gtin"] = BARKOD
    ted.rows["K1"]["gtin"] = "5901234123457"
    biz, bir, _ = await _katalog(cl, ted)
    ilk = _ilanlar(bir)["K0"]
    assert ilk["gtin"] == BARKOD
    iki, t2, v = await _ikinci(cl, monkeypatch, ted, {"T9": {"name": "Tshirt pamuk (ithal)", "cat": "Kadın", "buy": 80, "stock": 7, "gtin": BARKOD},
                                                     "T8": {"name": "Bambaşka bir ürün", "cat": "Kadın", "buy": 50, "stock": 9}})
    simdi = lambda: _q("SELECT status, attributes FROM core.nodes WHERE id = %s", ilk["id"])[0]  # noqa: E731
    durum, a = simdi()
    assert durum == "active" and a["supply"]["job"] == iki and a["supply"]["sku"] == "T9" and a["product"]["price"]["amount"] == 115
    assert (a["title"], a["photos"], a["type"]) == (ilk["title"], ilk["photos"], ilk["type"]) and a["order"]["items"][0] == {**ilk["order"]["items"][0], "price_try": 115, "stock": 7}
    assert set(_ilanlar(iki)) == {"T9", "T8"} and len(_ilanlar(bir)) == 5                                  # ikinci ilan acilmadi
    assert v["joined"] == [{"sku": "T9", "id": ilk["id"], "name": ilk["title"], "sells": True, "others": ["bayi.ornek-tedarik.com"]}] and not v["twins"]
    x = (await cl.get(f"/v1/listings/{ilk['id']}")).json()["listing"]
    assert [(s["host"], s["sku"], s["buy"], s["stock"], s["sells"]) for s in x["suppliers"]] == [("oteki-toptan.com", "T9", 80, 7, True), ("bayi.ornek-tedarik.com", "K0", 100, 20, False)]
    # yeniden okununca el degistirmez, sayfanin yuzu ayni kalir
    await _oku(cl, bir)
    await _oku(cl, iki)
    assert simdi()[1]["supply"]["job"] == iki and simdi()[1]["photos"] == ilk["photos"]
    # siparis satan tedarikciye gider ve ilan sonra el degistirse de orada kalir
    alici = await _new_guest(cl)
    o = await _buy(cl, ilk["id"], 20500, qty=1, choice=None, total_try=205)
    assert "oteki-toptan" not in str((await cl.get(f"/v1/listings/{ilk['id']}")).json())
    await _as(cl, biz)
    t2.rows["T9"]["stock"] = 0
    await _oku(cl, iki)
    await _bekle(cl, bir)
    durum, a = simdi()
    assert durum == "active" and a["supply"]["job"] == bir and a["supply"]["sku"] == "K0" and a["product"]["price"]["amount"] == 140
    r = (await cl.get(f"/v1/orders/{o}/supplier")).json()
    assert r["host"] == "oteki-toptan.com" and {"k": "Stok kodu", "v": "T9"} in r["rows"]
    assert alici
    # satan tedarikci durdurulunca oteki surdurur
    t2.rows["T9"]["stock"] = 7
    await _oku(cl, iki)
    assert simdi()[1]["supply"]["job"] == iki
    assert (await cl.post(f"/v1/jobs/{iki}/supply/pause")).status_code == 200
    await _bekle(cl, bir)
    assert simdi()[0] == "active" and simdi()[1]["supply"]["job"] == bir


async def test_closing_the_first_supplier_keeps_the_product(client, ted, monkeypatch):  # noqa: F811
    cl = client
    ted.rows["K0"]["gtin"] = BARKOD
    _, bir, _ = await _katalog(cl, ted)
    ilk = _ilanlar(bir)["K0"]["id"]
    iki, *_ = await _ikinci(cl, monkeypatch, ted, {"T9": {"name": "Tshirt pamuk", "cat": "Kadın", "buy": 80, "stock": 7, "gtin": BARKOD}})
    _q("UPDATE core.intents SET state = 'closed' WHERE id = %s", bir)
    await _oku(cl, iki)
    durum, a = _q("SELECT status, attributes FROM core.nodes WHERE id = %s", ilk)[0]
    assert durum == "active" and a["title"].startswith("Tshirt") and len(a["photos"]) == 1                 # yuzunu artik kalan tedarikci verir
    assert _q("SELECT count(*) FROM core.page_images WHERE id = %s", a["photos"][0])[0][0] == 1


async def test_without_barcode_the_seller_decides(client, ted, monkeypatch):  # noqa: F811
    """Barkod yoksa kendiliginden birlesmez: once sorulur, aynisi tek ilan, farklisi ayri ilan olur; sonradan ayrilabilir."""
    cl = client
    _, bir, _ = await _katalog(cl, ted)
    iki, _, v = await _ikinci(cl, monkeypatch, ted, {"T1": {"name": "Pamuklu tişört model 1", "cat": "Kadın", "buy": 60, "stock": 7},
                                                     "T2": {"name": "Pamuklu tişört model 2", "cat": "Kadın", "buy": 60, "stock": 7},
                                                     "T7": {"name": "Pamuklu tişört model 77", "cat": "Kadın", "buy": 60, "stock": 7}})
    assert {t["sku"] for t in v["twins"]} == {"T1", "T2"} and set(_ilanlar(iki)) == {"T7"}                 # numarasi celisen ayri urundur
    assert (await cl.post(f"/v1/jobs/{iki}/supply/same", json={"yes": ["T7"]})).status_code == 409
    r = await cl.post(f"/v1/jobs/{iki}/supply/same", json={"yes": ["T1"], "no": ["T2"]})
    assert r.status_code == 200, r.text
    v = await _bekle(cl, iki)
    a = _ilanlar(iki)
    assert set(a) == {"T1", "T2", "T7"} and not v["twins"] and [j["sku"] for j in v["joined"]] == ["T1"]
    ortak = a["T1"]["id"]
    assert ortak not in {x["id"] for x in _ilanlar(bir).values()} and a["T2"]["id"] != _ilanlar(bir)["K2"]["id"]
    assert (await cl.post(f"/v1/jobs/{iki}/supply/same", json={"no": ["T1"]})).status_code == 200          # yanlis birlestirme geri alinir
    v = await _bekle(cl, iki)
    await _bekle(cl, bir)
    assert not v["joined"] and _ilanlar(iki)["T1"]["id"] != ortak == _ilanlar(bir)["K1"]["id"] and _ilanlar(bir)["K1"]["status"] == "active"


async def test_catalog_listings_follow_the_file(client, ted):  # noqa: F811
    cl = client
    biz, iid, v = await _katalog(cl, ted)
    assert v["state"] == "live" and v["live"] == 6 and not v["held"], v
    a = _ilanlar(iid)
    k = a["K0"]
    assert k["product"]["price"]["amount"] == 140 and k["order"]["items"][0]["stock"] == 20 and len(k["photos"]) == 1
    assert "100" not in str({x: y for x, y in k.items() if x not in ("supply", "photos", "id", "expires_at", "role_ref")})     # alis fiyati herkese acik kayitta yok
    f = (await cl.get(f"/v1/listings/{k['id']}")).json()["listing"]
    assert f["title"] and f["until"] is None and f["own_intent_id"] == iid
    assert [(s["host"], s["sku"], s["stock"], s["buy"], s["sells"]) for s in f["suppliers"]] == [("bayi.ornek-tedarik.com", "K0", 20, 100, True)]
    assert "stok kodu K0" in str(f["screen"])                                       # sahibi nereden geldigini gorur
    await _new_guest(cl)
    x = await cl.get(f"/v1/listings/{k['id']}")
    assert x.status_code == 200 and x.json()["listing"]["own_intent_id"] is None and "suppliers" not in x.json()["listing"]
    assert not [w for w in ("K0", "tedarik", iid) if w in x.text]                   # alici tedarikciyi ve stok kodunu gormez
    r = await cl.post(f"/v1/listings/{k['id']}/interest", json={"phone": "0532 111 22 33", "note": "Mavisi var mı?", "consent": True})
    await _as(cl, biz)
    assert r.status_code == 200 and [i["note"] for i in (await _bekle(cl, iid))["interests"]] == ["Mavisi var mı?"], r.text
    # yalniz degisen yazilir: fiyat, stok; biten ve dosyadan cikan urun kalkar; resim yeniden indirilmez
    n = ted.images
    ted.rows["K0"]["buy"], ted.rows["K1"]["stock"] = 110, 0
    del ted.rows["K2"]
    v = await _oku(cl, iid)
    b = _ilanlar(iid)
    assert v["live"] == 4 and b["K0"]["product"]["price"]["amount"] == 155 and b["K1"]["status"] == b["K2"]["status"] == "archived"
    assert b["K3"] == a["K3"] | {"expires_at": b["K3"]["expires_at"]} and ted.images == n
    # bir anda cok degisen fiyat saticiyi bekler
    ted.rows["K3"]["buy"] = 10
    v = await _oku(cl, iid)
    assert v["live"] == 3 and v["jump"][0]["name"].endswith("3") and _ilanlar(iid)["K3"]["status"] == "archived"
    assert (await cl.post(f"/v1/jobs/{iid}/supply/prices")).status_code == 200
    v = await _bekle(cl, iid)
    assert v["live"] == 4 and not v["jump"] and _ilanlar(iid)["K3"]["product"]["price"]["amount"] == 15
    # dosya okunamazsa hicbir sey degismez
    ted.down = True
    v = await _oku(cl, iid)
    assert v["live"] == 4 and "cevap vermedi" in v["error"]
    ted.down = False
    # urunlerin cogu kaybolduysa uygulanmaz, sorulur
    kalan = ted.rows
    ted.rows = {"K0": kalan["K0"]}
    v = await _oku(cl, iid)
    assert v["live"] == 4 and v["drop"] == {"was": 5, "now": 1} and v["error"] is None
    assert (await cl.post(f"/v1/jobs/{iid}/supply/drop")).status_code == 200
    v = await _bekle(cl, iid)
    assert v["live"] == 1 and not v["drop"]
    # yeni baglanti hemen okunur, urunler yerinde kalir
    ted.rows["K0"]["stock"] = 11
    assert (await cl.post(f"/v1/jobs/{iid}/supply/links", json={"links": ted.url + "&yeni=1"})).status_code == 200
    assert (await _bekle(cl, iid))["live"] == 1 and _ilanlar(iid)["K0"]["order"]["items"][0]["stock"] == 11
    # durdur, surdur, kapat
    assert (await cl.post(f"/v1/jobs/{iid}/supply/pause")).json()["live"] == 0
    assert (await cl.post(f"/v1/jobs/{iid}/supply/resume")).status_code == 200
    assert (await _bekle(cl, iid))["live"] == 1
    assert (await cl.post(f"/v1/jobs/{iid}/close")).status_code == 200
    assert not [x for x in _ilanlar(iid).values() if x["status"] == "active"]
    assert _q("SELECT sealed, key_hash, snapshot, state FROM core.supply_feeds WHERE intent_id = %s", iid)[0] == (None, None, None, "closed")
    assert _q("SELECT count(*) FROM core.page_images WHERE intent_id = %s", iid)[0][0] == 0


async def test_catalog_order_goes_to_supplier(client, ted):  # noqa: F811
    cl = client
    biz, iid, _ = await _katalog(cl, ted)
    lid = _ilanlar(iid)["K0"]["id"]
    cust = await _new_guest(cl)
    oid = await _buy(cl, lid, 37000, qty=2, choice=None, total_try=370)
    mine = str((await cl.get("/v1/bookings")).json()["orders"])
    assert "supply" not in mine and "K0" not in mine               # alici tedarikciyi gormez
    assert (await cl.get(f"/v1/orders/{oid}/supplier")).status_code == 404

    await _as(cl, biz)
    v = await _bekle(cl, iid)
    o = next(x for x in v["orders"] if x["id"] == oid)
    assert o["supply"] == {"host": "bayi.ornek-tedarik.com", "sent_at": None, "can_send": True}
    s = (await cl.get(f"/v1/orders/{oid}/supplier")).json()
    rows = {r["k"]: r["v"] for r in s["rows"]}
    assert rows["Stok kodu"] == "K0" and rows["Adet"] == "2" and rows["Alıcı"] == "Ayşe Yılmaz" and rows["Adres"] and s["buy"] == 200 and s["enough"]
    # iletilmemis siparis tedarikcinin stogundan dusulur; iletilince dosyadaki sayi gecerlidir
    await _oku(cl, iid)
    assert _ilanlar(iid)["K0"]["order"]["items"][0]["stock"] == 18
    assert (await cl.post(f"/v1/orders/{oid}/supplier")).status_code == 200
    ted.rows["K0"]["stock"] = 15
    v = await _oku(cl, iid)
    assert _ilanlar(iid)["K0"]["order"]["items"][0]["stock"] == 15 and next(x for x in v["orders"] if x["id"] == oid)["supply"]["sent_at"]
    await _do(cl, oid, "shipped", carrier="Yurtiçi Kargo", tracking="1234567890")
    await _as(cl, cust)
    assert "supply" not in str((await cl.get("/v1/bookings")).json()["orders"])


async def test_seller_picks_categories_by_talking(client, ted):  # noqa: F811
    """Yazilan cumle kartta isaretlenecek secimi dondurur; hicbir sey kaydedilmez, yayina girmez. Baska bir istek ayri is olur."""
    from app.llm import client as llm
    from app.llm.base import LLMResult

    cl = client
    for i, cat in enumerate(["Telefon > Kılıflar", "Telefon > Kılıflar", "Kadın > Küpe", "Kadın > Kolye", "Mutfak > Termos", "Mutfak > Bardak"]):
        ted.rows[f"K{i}"]["cat"] = cat
    _, iid = await _ac(cl, ted)
    await _bekle(cl, iid)

    async def yaz(t: str) -> dict:
        r = await cl.post("/v1/chat", json={"message": t, "intent_id": iid})
        assert r.status_code == 200, r.text
        return r.json()
    r = await yaz("telefon kılıflarını ekle")
    assert r["pick"]["on"] == ["Telefon > Kılıflar"] and "2 ürün" in r["reply"] and r["intent_id"] == iid
    from app.supply import talk
    assert talk._list(["Erkek > Saat", "Kadın > Saat", "Kadın > Küpe", "Kadın > Kolye", "Mutfak > Tava"]) == "Saat, Küpe, Kolye ve 2 kategori daha"      # karttaki sayiyla ayni
    assert (await yaz("kârı %45 yap"))["pick"]["rule"] == {"percent": 45}
    r = await yaz("Telefon kılıfı %40")                     # kategori adiyla soylenen oran yalniz onundur
    assert r["pick"]["percents"] == {"Telefon > Kılıflar": 40} and not r["pick"]["rule"] and "Bunlarda kâr yüzde 40" in r["reply"]
    r = await yaz("fayton %20")
    assert not r["pick"]["rule"] and not r["pick"]["percents"] and "fayton" in r["reply"]
    r = await yaz("hepsine %35 kâr koy")
    assert r["pick"]["reset"] and not r["pick"]["on"] and r["pick"]["rule"] == {"percent": 35} and "Bütün ürünlerde" in r["reply"]
    assert "fayton" in (await yaz("fayton ekle"))["reply"]
    assert not any(c["on"] for c in (await _bekle(cl, iid))["categories"])
    akis = str((await cl.get(f"/v1/jobs/{iid}/timeline")).json())
    assert "telefon kılıflarını ekle" in akis and "İşaretledim" in akis

    class Model:
        name, tier, sent = "deneme", 0, ""

        async def complete_json(self, system, user, *, purpose, **_):
            assert purpose == "catalog"
            Model.sent = user
            names = json.loads(user)["kategoriler"]
            at = [int(n.split(":")[0]) for n in names if "Kadın" in n]
            return LLMResult(text=json.dumps({"ilgili": True, "ekle": [*at, 999, "x"], "kar_yuzde": 70}), provider="deneme", model="m", input_tokens=1, output_tokens=1, cost_usd=0.0)
    llm.set_provider(Model())
    try:
        p = (await yaz("takıları ekle"))["pick"]
    finally:
        llm.set_provider(None)
    assert sorted(p["on"]) == ["Kadın > Kolye", "Kadın > Küpe"] and p["rule"] == {}      # listede olmayan sira ve soylenmemis yuzde alinmaz
    assert "tişört" not in Model.sent and "101" not in Model.sent and ANAHTAR not in Model.sent   # urun, fiyat ve anahtar gitmez
    r = await yaz("Evimi boyatmak istiyorum")
    assert "pick" not in r
    await _new_guest(cl)                                                # baskasinin katalogu duyulmaz
    assert "pick" not in await yaz("telefon kılıflarını ekle")


async def test_category_has_its_own_margin(client, ted):  # noqa: F811
    """Kendi orani olan kategori o oranla, gerisi genel oranla satilir; oran degisince yalniz o urunler yenilenir."""
    cl = client
    for i in range(3):
        ted.rows[f"K{i}"]["cat"] = "Telefon > Kılıflar"
    _, iid = await _ac(cl, ted)
    v = await _bekle(cl, iid)
    await _seller(cl)
    _q("UPDATE core.sellers SET live = coalesce(draft, live), draft = NULL, status = 'active' WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s) RETURNING 1", iid)
    v = await _yayinla(cl, iid, v, percents={"Telefon > Kılıflar": 100, "Olmayan": 5})
    fiyat = lambda: dict(_q("SELECT attributes #>> '{supply,sku}', (attributes #>> '{product,price,amount}')::numeric::int FROM core.nodes WHERE source = 'supply' AND status = 'active' AND attributes #>> '{supply,job}' = %s", iid))  # noqa: E731
    assert fiyat() == {"K0": 200, "K1": 205, "K2": 205, "K3": 145, "K4": 150, "K5": 150}
    assert {c["name"]: c["percent"] for c in v["categories"]} == {"Telefon > Kılıflar": 100, "Giyim > Tişört": None}
    assert {s["sku"]: s["price"] for s in v["samples"]}["K0"] == 200
    v = await _yayinla(cl, iid, v, percents={"Telefon > Kılıflar": 60})          # satici onayladi: fark buyuk olsa da bekletilmez
    assert fiyat() == {"K0": 160, "K1": 165, "K2": 165, "K3": 145, "K4": 150, "K5": 150} and not v["jump"]


async def test_buyer_sees_goods_on_sale_first(client, ted, monkeypatch):  # noqa: F811
    """"Telefon kılıfı almak istiyorum" yazan once hemen alabilecegi urunleri gorur. Telefon arayana kilif cikmaz; satista
    uyan yoksa, satan yaziyorsa ya da kisi isi baslatirsa cumle eskisi gibi is olur."""
    from app import catalog, ratelimit
    from app.db.pool import anon_tx
    monkeypatch.setattr(catalog, "_current", catalog.current())
    async with anon_tx() as conn:
        await catalog.refresh(conn)
    cl = client
    ted.rows["K0"] |= {"name": "iPhone 13 Uyumlu Silikon Kılıf", "cat": "Kılıf"}
    ted.rows["K1"] |= {"name": "Samsung A54 Telefon Kılıfı Siyah", "cat": "Kılıf"}
    _, iid = await _ac(cl, ted)
    v = await _bekle(cl, iid)
    tur = next(t["id"] for t in v["types"] if t["label"].startswith("Telefon aks"))
    await _seller(cl)
    _q("UPDATE core.sellers SET live = coalesce(draft, live), draft = NULL, status = 'active' WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s) RETURNING 1", iid)
    await _yayinla(cl, iid, v, categories={c["name"]: tur if c["name"] == "Kılıf" else c["type"] for c in v["categories"]})

    async def yaz(t, **kw):
        ratelimit.reset()
        await _new_guest(cl)
        r = (await cl.post("/v1/chat", json={"message": t, **kw})).json()
        b = next((b for b in (r["screen"] or {}).get("blocks", []) if b["type"] == "results"), None)
        assert (b is None) == bool(r["intent_id"]), t
        return b and {x["title"].split()[0] for x in b["items"]}
    assert await yaz("telefon kılıfı almak istiyorum") == {"iPhone", "Samsung"}
    assert await yaz("iphone 13 kılıfı almak istiyorum") == {"iPhone"}
    for t in ("telefon almak istiyorum", "siyah telefon almak istiyorum", "iphone 13 almak istiyorum", "telefon kılıfı satmak istiyorum"):
        assert await yaz(t) is None, t
    assert await yaz("telefon kılıfı almak istiyorum", start=True) is None
    _q("UPDATE core.nodes SET attributes = attributes - 'order' WHERE source = 'supply' AND attributes #>> '{supply,job}' = %s RETURNING 1", iid)
    assert await yaz("telefon kılıfı almak istiyorum") is None              # stokla satisa konmamis ilan bugunku yoldan


async def test_buying_words_the_rules_do_not_know_reach_the_goods(client, ted, monkeypatch):  # noqa: F811
    """Kuralin tanimadigi sozle alisveris ("annem için şık bir şey"): niyeti ve rafi model soyler, urunu cekirdek bulur. Satilmayan
    ada, tutar sinirina, uydurma tura ve almak disindaki niyete urun cikmaz; o zaman cumle eskisi gibi is olur ya da cevaplanir."""
    from app import catalog, ratelimit
    from app.agent import shelf
    from app.db.pool import anon_tx
    from app.llm import client as llm
    from app.llm.base import LLMResult
    from app.llm.fake import FakeProvider
    monkeypatch.setattr(catalog, "_current", catalog.current())
    async with anon_tx() as conn:
        await catalog.refresh(conn)
    ad = lambda bas: next((k, t.label) for k, t in catalog.current().types.items() if t.label.startswith(bas))  # noqa: E731
    (taki, takilar), (aksesuar, aksesuarlar) = ad("Takı"), ad("Telefon aks")
    ted.rows["K0"] |= {"name": "Gümüş Kalp Kolye", "cat": "Takı"}
    ted.rows["K1"] |= {"name": "İnci Küpe", "cat": "Takı"}
    ted.rows["K2"] |= {"name": "Silikon Kılıf Siyah", "cat": "Kılıf"}
    ted.rows["K3"] |= {"name": "Bitmiş Kılıf", "cat": "Kılıf", "stock": 0}
    cl = client
    _, iid = await _ac(cl, ted)
    v = await _bekle(cl, iid)
    await _seller(cl)
    _q("UPDATE core.sellers SET live = coalesce(draft, live), draft = NULL, status = 'active' WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s) RETURNING 1", iid)
    await _yayinla(cl, iid, v, categories={c["name"]: {"Takı": taki, "Kılıf": aksesuar}.get(c["name"], c["type"]) for c in v["categories"]})
    shelf.forget()
    RAF = {
        "annem mutlu olsun istiyorum": ("buy", [{"tur": takilar, "ad": []}], None),
        "telefonuma kap lazım": ("buy", [{"tur": aksesuarlar, "ad": ["kap", "kılıf"]}], None),
        "matara lazım": ("buy", [{"tur": aksesuarlar, "ad": ["matara"]}], None),
        "uçan halı lazım": ("buy", [{"tur": "Uçan halı", "ad": []}, "bozuk", {"ad": []}], None),
        "bana 5 liraya kadar takı lazım": ("buy", [{"tur": takilar, "ad": []}], None),
        "kayıp kolyemi arıyorum": ("answer", [], "Üzüldüm, en son nerede gördün?"),
        "kolyemi tamir ettireceğim": ("get_service", [{"tur": takilar, "ad": ["kolye"]}], None),
        "sevgilime ne alsam": ("answer", [{"tur": takilar, "ad": []}, {"tur": aksesuarlar, "ad": []}], "Takı her zaman sevindirir."),
    }

    class Model(FakeProvider):
        gelen: dict = {}
        isten: dict = {}

        async def complete_json(self, system, user, *, purpose, **kw):
            c = json.loads(user.split("\n\nOnceki")[0]) if purpose == "converse" else {}
            if "iptal" in str(c.get("yeni_mesaj")):
                return LLMResult(text=json.dumps(self.isten), provider=self.name, model="d")
            if purpose == "shelf":                                               # listedekilerden yalniz ilki istenen seydir
                return LLMResult(text=json.dumps({"ayni": [1]}), provider=self.name, model="d")
            if (raf := RAF.get(c.get("ilk_cumle"))) is None or c.get("niyet"):
                return await super().complete_json(system, user, purpose=purpose, **kw)
            self.gelen[c["ilk_cumle"]] = c
            if "satistaki_turler" not in c or raf[0] == "get_service":            # raf bos cikti: ilk soru yeniden istendi
                d = json.loads((await super().complete_json(system, user, purpose=purpose, **kw)).text)
                return LLMResult(text=json.dumps({**d, "raflar": raf[1] if raf[0] == "get_service" else []}), provider=self.name, model="d")
            return LLMResult(text=json.dumps({"kind": raf[0], "reply": raf[2] or "Bakalım.", "raflar": raf[1], "card": None}), provider=self.name, model="d")
    llm.set_provider(m := Model())

    async def yaz(t, **kw):
        ratelimit.reset()
        await _new_guest(cl)
        r = (await cl.post("/v1/chat", json={"message": t, **kw})).json()
        b = next((b for b in (r["screen"] or {}).get("blocks", []) if b["type"] == "results"), None)
        assert not (b and r["intent_id"]), t
        return r, b and {x["title"].split()[-1] for x in b["items"]}
    try:
        # Baska bir isin icinden de: urun satistaysa yeni is acilmaz, liste o sohbete gelir; vazgecilen isi kapatmak sorulur
        await _new_guest(cl)
        boya = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
        m.isten = {"kind": "smalltalk", "vazgec": True, "reply": "Tamam.", "card": None, "raflar": [{"tur": takilar, "ad": []}],
                   "also": [{"kind": "buy", "title": "Takı almak", "object": "takı", "action": "almak"}]}
        r = (await cl.post("/v1/chat", json={"message": "iptal, takı arıyorum", "intent_id": boya})).json()
        b = next(b for b in r["screen"]["blocks"] if b["type"] == "results")
        assert {x["title"].split()[-1] for x in b["items"]} == {"Kolye", "Küpe"} and r["ask_close"] and not r["spawned"] and "ptal" not in b["start"]
        r, var = await yaz("annem mutlu olsun istiyorum")
        assert var == {"Kolye", "Küpe"} and m.gelen["annem mutlu olsun istiyorum"]["satistaki_turler"].count(takilar) == 1
        assert (await yaz("telefonuma kap lazım"))[1] == {"Siyah"}                 # stogu biten gosterilmez
        for t in ("uçan halı lazım", "bana 5 liraya kadar takı lazım"):
            r, var = await yaz(t)
            assert var is None and r["intent_id"], t
        r, var = await yaz("matara lazım")                                       # adi satista yok: modelin sectigi, nedeniyle
        b = next(b for b in r["screen"]["blocks"] if b["type"] == "results")
        assert not var and len(b["near"]) == 1 and all("matara" in x["why"][0] for x in b["near"]) and "tam uyan ürün yok" in r["reply"]
        r, var = await yaz("kayıp kolyemi arıyorum")                              # kural kolyeyi tanir, kayibi tanimaz
        assert var is None and r["intent_id"] is None and "nerede" in r["reply"]
        assert (await yaz("kolyemi tamir ettireceğim"))[1] is None
        r, var = await yaz("sevgilime ne alsam")
        assert var >= {"Kolye", "Küpe", "Siyah"} and r["reply"].startswith("Takı") and r["suggestions"] == [takilar, aksesuarlar]
        r, var = await yaz("annem mutlu olsun istiyorum", start=True)             # kisi isi kendisi baslatti
        assert var is None and r["intent_id"]
        # Dokunarak: turu ve almak islemini secene urunler gelir, model cagrilmaz; ust tur altindakileri getirir. Satisi olmayan
        # tur ya da baska islem iste kalir
        d = (await cl.get("/v1/equation")).json()
        assert {taki, aksesuar} <= {t["key"] for t in d["goods"]} & {t["key"] for t in d["all_types"]} and "buy" in d["shelf"]
        ust = next(k for k in catalog.path(taki)[1:] if k not in catalog.path(aksesuar))
        assert any(taki in {k["key"] for k in t["kids"]} for t in d["types"]) and ust in d["on_sale"]
        assert all(not t["journeys"] or "buy" in t["journeys"] for t in d["all_types"] if t["key"] in d["on_sale"])
        bos = next(t.key for t in catalog.current().types.values() if "buy" in t.routes and t.key not in d["on_sale"])
        once = len(m.gelen)
        for tur, islem, urun in ((taki, "buy", {"Kolye", "Küpe"}), (ust, "buy", {"Kolye", "Küpe"}), (taki, "sell_asset", None), (bos, "buy", None)):
            r, var = await yaz("bunu seçtim", start=True, chosen={"type": tur, "journey": islem})
            assert var == urun and bool(r["intent_id"]) == (urun is None), (tur, islem)
        assert len(m.gelen) == once
        # Is acan kisinin onerisinde de ayni urun satin alinabilir gorunur: saticisinin adi ve fiyatiyla
        r, _ = await yaz("gümüş kalp kolye almak istiyorum", start=True)
        o = next(x for x in (await cl.get(f"/v1/jobs/{r['intent_id']}/match")).json()["suggestions"] if x["title"].endswith("Kolye"))
        # Hizmet isteyenin isine urun, adi benziyor diye konmaz
        r, _ = await yaz("gümüş kalp kolye tamiri yaptırmak istiyorum", start=True)
        assert not [x for x in (await cl.get(f"/v1/jobs/{r['intent_id']}/match")).json()["suggestions"] if x.get("buy")]
        assert o["buy"] and o["seller"] and "TL" in o["price"]
        async with anon_tx() as conn:
            bilgi, turler = await shelf.facts(conn)
        assert {takilar, aksesuarlar} <= set(turler) and "gün" in bilgi["kargoya_verilme"] and "kart" in bilgi["odeme"].lower() and "14" in bilgi["iade"]
        from app.agent import answers
        from app.db.pool import owner_tx
        ben = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
        async with owner_tx(ben) as conn:                                         # sozcugu tutmayan liste de modelden gecer
            liste = {"items": [{"title": "Yapboz seti"}, {"title": "Küpe seti"}], "near": [{"title": "Kap seti"}], "total": 2, "more": True}
            assert await shelf.only_same(conn, ben, "bıçak seti", liste) is liste
            r = await shelf.only_same(conn, ben, "bıçak seti", {**liste, "missed": ["bıçak"]})
            assert (r["items"], r["near"], r["total"]) == ([{"title": "Yapboz seti"}], [], 1) and "more" not in r
        async with owner_tx(ben) as conn:                                         # iki kaynak ayni listeyi getirir: ekran bozulmaz
            a = await answers.respond(conn, ben, None, "ne satıyorsunuz",
                                      [{"kaynak": "satis", "goster": True}, {"kaynak": "arama", "ne": "kolye"}])
        assert [b["id"] for b in a.blocks].count("find") == 1
    finally:
        llm.set_provider(None)
        shelf.forget()


async def test_goods_are_seen_even_when_payment_is_closed(client, ted, monkeypatch):  # noqa: F811
    """"İç giyim arıyorum" yazan, kartla odeme kapaliyken de satistaki urunleri gorur; iki sozcuklu tur adi butun olarak aranir:
    "iç" sozcugu dusup pantolon, aciklamada "için" gecince termos gelmez. Satici kendi urununu de gorur."""
    from app import catalog, deals, ratelimit
    from app.db.pool import anon_tx
    monkeypatch.setattr(catalog, "_current", catalog.current())
    async with anon_tx() as conn:
        await catalog.refresh(conn)
    tur = next(k for k, t in catalog.current().types.items() if t.label.startswith("İç giyim"))
    ted.rows["K0"] |= {"name": "Kadın Dantelli Sütyen Takım", "cat": "Kadın > İç Giyim"}
    ted.rows["K1"] |= {"name": "Erkek Boxer Üçlü", "cat": "Erkek > İç Giyim"}
    ted.rows["K2"] |= {"name": "Kumaş Pantolon", "desc": "Günlük kullanım için, iç cebi var."}
    biz, iid = await _ac(client, ted)
    v = await _bekle(client, iid)
    await _seller(client)
    _q("UPDATE core.sellers SET live = coalesce(draft, live), draft = NULL, status = 'active' WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s) RETURNING 1", iid)
    await _yayinla(client, iid, v, categories={c["name"]: tur if "İç Giyim" in c["name"] else "giyim" for c in v["categories"]})

    async def yaz(t):
        ratelimit.reset()
        r = (await client.post("/v1/chat", json={"message": t})).json()
        b = next((b for b in (r["screen"] or {}).get("blocks", []) if b["type"] == "results"), None)
        assert (b is None) == bool(r["intent_id"]), t
        return b and {x["title"].split()[1] for x in b["items"]}
    ic = {"Dantelli", "Boxer"}
    assert await yaz("iç giyim arıyorum") == ic                              # sahibi
    await _new_guest(client)
    assert await yaz("iç giyim arıyorum") == ic

    async def kapali(conn):
        return False
    monkeypatch.setattr(deals, "ready", kapali)
    for t in ("iç giyim arıyorum", "iç giyim almak istiyorum", "iç giyim", "iç giyim göster"):
        assert await yaz(t) == ic, t
    assert await yaz("boxer") == {"Boxer"}
    assert await yaz("iç giyim satmak istiyorum") is None
    # Tedarikcinin kategorisi genel ture dustuyse liste bos kalmaz: en yakinlari, nedeni yazili gelir
    _q("UPDATE core.nodes SET attributes = attributes || '{\"type\": \"giyim\"}' WHERE source = 'supply' AND attributes #>> '{supply,job}' = %s RETURNING 1", iid)
    ratelimit.reset()
    b = next(b for b in (await client.post("/v1/chat", json={"message": "iç giyim arıyorum"})).json()["screen"]["blocks"] if b["type"] == "results")
    assert not b["items"] and b["near"] and all("yazmıyor" in x["why"][0] for x in b["near"])


async def test_a_type_is_not_everything_inside_it(client, ted, monkeypatch):  # noqa: F811
    """"Tişört arıyorum" yazana Giyim'deki ic giyim "buna uyan" diye gelmez: ne aranacagini model soyler, cekirdek urunun kendi
    adina bakar. Satista yoksa baska urun konmaz, is olur; varsa baska yazilisi da ("T-Shirt") bulunur."""
    from app import catalog, ratelimit
    from app.agent import answers, shelf
    from app.db.pool import anon_tx, owner_tx
    from app.llm import client as llm
    from app.llm.base import LLMResult
    from app.llm.fake import FakeProvider
    monkeypatch.setattr(catalog, "_current", catalog.current())
    async with anon_tx() as conn:
        await catalog.refresh(conn)
    ted.rows = {f"K{i}": {"name": n, "cat": "Kadın", "buy": 100 + i, "stock": 20}
                for i, n in enumerate(("Dantelli Fantazi İç Giyim", "Siyah Sütyen Takımı", "Saten Gecelik", "Tül Babydoll", "Dantelli Jartiyer", "Pamuklu Külot"))}
    biz, iid = await _ac(client, ted)
    v = await _bekle(client, iid)
    await _seller(client)
    _q("UPDATE core.sellers SET live = coalesce(draft, live), draft = NULL, status = 'active' WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s) RETURNING 1", iid)
    await _yayinla(client, iid, v, categories={c["name"]: "giyim" for c in v["categories"]})
    shelf.forget()
    raf = [{"tur": catalog.get("giyim").label, "ad": ["tişört", "t-shirt"]}]
    ayni: list[str] = []      # modelin "istenen sey budur" dedigi urunler
    soruldu: list[dict] = []

    class Model(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            if purpose == "shelf":
                soruldu.append(q := json.loads(user))
                return LLMResult(text=json.dumps({"ayni": [x["no"] for x in q["urunler"] if x["ad"] in ayni] + [999]}), provider=self.name, model="d")
            r = await super().complete_json(system, user, purpose=purpose, **kw)
            if purpose != "converse":
                return r
            c = json.loads(user.split("\n\nOnceki")[0])
            d = {"kind": "buy", "reply": "Bakalım.", "raflar": raf, "card": None} if "satistaki_turler" in c else {**json.loads(r.text), "kind": "buy", "raflar": []}
            return LLMResult(text=json.dumps(d), provider=self.name, model="d")
    llm.set_provider(Model())

    async def yaz(t):
        ratelimit.reset()
        await _new_guest(client)
        r = (await client.post("/v1/chat", json={"message": t})).json()
        b = next((b for b in (r["screen"] or {}).get("blocks", []) if b["type"] == "results"), None)
        return r, b and [x["title"] for x in (*b["items"], *b["near"])]
    try:
        for t in ("Tişört arıyorum", "siyah tişört arıyorum", "Tişört yok mu"):
            r, var = await yaz(t)
            assert var is None and r["intent_id"], t
        # Adi hicbir urunde gecmeyeni kural degil model eler: secmedigi hicbir urun gorunmez, sectigi nedeniyle gorunur
        assert soruldu and {"Saten Gecelik", "Tül Babydoll"} <= {x["ad"] for x in soruldu[0]["urunler"]} and "tişört" in soruldu[0]["aranan"]
        raf[0]["ad"], ayni[:] = ["yatak kıyafeti"], ["Saten Gecelik"]
        r, var = await yaz("yatak kıyafeti arıyorum")
        assert var == ["Saten Gecelik"] and r["intent_id"] is None
        raf[0]["ad"], ayni[:] = ["tişört", "t-shirt"], []
        async with owner_tx(_q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]) as conn:      # vitrin de onun yerine konmaz
            a = await answers.respond(conn, _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0], None, "tişört var mı",
                                      [{"kaynak": "satis", "goster": True}, {"kaynak": "arama", "ne": "tişört"}])
        assert not [b for b in a.blocks if b["id"] == "find"]
        _q("UPDATE core.nodes SET name = 'Erkek T-Shirt Basic' WHERE source = 'supply' AND name LIKE 'Pamuklu%%' AND attributes #>> '{supply,job}' = %s RETURNING 1", iid)
        r, var = await yaz("Tişört arıyorum")
        assert var == ["Erkek T-Shirt Basic"] and r["intent_id"] is None
    finally:
        llm.set_provider(None)
        shelf.forget()


async def test_missing_product_offers_substitutes_and_services(client, ted, monkeypatch):  # noqa: F811
    """Aranan satista yoksa muadili gosterilir: ayri baslikta ve nedeniyle, "bu" diye degil. Muadili modelden gecmeyen urun
    gorunmez; ayni ihtiyaci gideren hizmet de onerilir, yalniz katalogda varsa. Aranan varsa muadile hic bakilmaz."""
    from app import catalog, ratelimit
    from app.agent import shelf
    from app.db.pool import anon_tx
    from app.llm import client as llm
    from app.llm.base import LLMResult
    from app.llm.fake import FakeProvider
    monkeypatch.setattr(catalog, "_current", catalog.current())
    async with anon_tx() as conn:
        await catalog.refresh(conn)
    ted.rows = {f"K{i}": {"name": n, "cat": "Ev", "buy": 100 + i, "stock": 20}
                for i, n in enumerate(("Krem Stor Perde", "Beyaz Jaluzi", "Perde Rayı", "Kadife Kırlent", "Pamuklu Havlu", "Keten Masa Örtüsü"))}
    _, iid = await _ac(client, ted)
    v = await _bekle(client, iid)
    await _seller(client)
    _q("UPDATE core.sellers SET live = coalesce(draft, live), draft = NULL, status = 'active' WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s) RETURNING 1", iid)
    await _yayinla(client, iid, v, categories={c["name"]: "giyim" for c in v["categories"]})
    shelf.forget()
    tur = catalog.get("giyim").label
    istek: dict = {}
    muadil: dict[str, str] = {}
    soruldu: list[dict] = []

    class Model(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            if purpose == "shelf":
                soruldu.append(q := json.loads(user))
                return LLMResult(text=json.dumps({"ayni": [], "muadil": [{"no": x["no"], "neden": muadil[x["ad"]]} for x in q["urunler"] if x["ad"] in muadil]
                                                  + [{"no": 999, "neden": "yok"}, "bozuk"]}), provider=self.name, model="d")
            r = await super().complete_json(system, user, purpose=purpose, **kw)
            if purpose != "converse":
                return r
            c = json.loads(user.split("\n\nOnceki")[0])
            d = {"kind": "buy", "reply": "Bakalım.", "card": None, **istek} if "satistaki_turler" in c else {**json.loads(r.text), "kind": "buy", "raflar": []}
            return LLMResult(text=json.dumps(d), provider=self.name, model="d")
    llm.set_provider(Model())

    async def yaz(t):
        ratelimit.reset()
        soruldu.clear()
        await _new_guest(client)
        r = (await client.post("/v1/chat", json={"message": t})).json()
        return r, next((b for b in (r["screen"] or {}).get("blocks", []) if b["type"] == "results"), None)
    try:
        istek["raflar"] = [{"tur": tur, "ad": ["tül perde"]}, {"tur": tur, "ad": ["stor", "jaluzi", "ray"], "muadil": True}]
        muadil |= {"Krem Stor Perde": "ışığı keser, camı aynı biçimde örter", "Beyaz Jaluzi": "%50 daha ucuz"}
        r, b = await yaz("tül perde arıyorum")
        assert not b["items"] and not b["near"] and r["intent_id"] is None and "satışta yok" in r["reply"] and "muadil" in r["reply"]
        assert {x["title"]: x["why"][0] for x in b["alts"]} == {"Krem Stor Perde": muadil["Krem Stor Perde"], "Beyaz Jaluzi": "aynı ihtiyacı karşılar"}
        assert b["start"] == "tül perde arıyorum"                                 # aradigini yine is olarak baslatabilir
        muadil.clear()                                                            # muadili de yok: eskisi gibi is olur
        r, b = await yaz("tül perde arıyorum")
        assert b is None and r["intent_id"]
        istek["hizmet"] = ["halı yıkama", "qwxz"]
        r, b = await yaz("tül perde arıyorum")
        assert [x["label"] for x in b["services"]] == [trade_label("halı yıkama")] and b["services"][0]["say"] and "hizmet" in r["reply"]
        istek["raflar"] = []
        r, b = await yaz("halı yıkama makinesi arıyorum")
        assert b["services"] and not b["items"] and r["intent_id"] is None
        istek.update(hizmet=[], raflar=[{"tur": tur, "ad": ["havlu"]}, {"tur": tur, "ad": ["kırlent"], "muadil": True}])
        r, b = await yaz("havlu arıyorum")
        assert [x["title"] for x in b["items"]] == ["Pamuklu Havlu"] and "alts" not in {k for k, v in b.items() if v} and not soruldu
    finally:
        llm.set_provider(None)
        shelf.forget()


def trade_label(text: str) -> str:
    from app.places.trades import trade_for
    return trade_for(text).label


async def test_closing_words_do_not_open_a_job(client):  # noqa: F811
    from app.agent import navigate

    await _new_guest(client)
    for t in ("Pencereyi kapat", "pencereyi kapatır mısın", "bu pencereyi kapat lütfen"):
        r = (await client.post("/v1/chat", json={"message": t})).json()
        assert r["leave"] and r["intent_id"] is None, t
    assert (await client.get("/v1/jobs")).json()["jobs"] == []
    assert not any(navigate.leaves(t) for t in ("pencereyi kapatacak usta lazım", "pencere yaptırmak istiyorum", "balkonu kapatmak istiyorum", "işi kapat"))


async def test_losing_products_wait_for_approval(client, ted):  # noqa: F811
    """Kargo gideri ve komisyon dusunce zarar eden urun sayisiyla gorunur, onaysiz yayinlanmaz; gider degisince onay yeniden istenir."""
    cl = client
    ted.rows["K0"]["buy"] = 1000
    _, iid = await _ac(cl, ted)
    v = await _bekle(cl, iid)
    await _seller(cl)
    _q("UPDATE core.sellers SET live = coalesce(draft, live), draft = NULL, status = 'active' WHERE owner_id = (SELECT owner_id FROM core.intents WHERE id = %s) RETURNING 1", iid)
    gider = {"costs": {"ship": 140, "fee": 5}}
    r = await cl.post(f"/v1/jobs/{iid}/supply/check", json={"categories": {c["name"]: c["type"] for c in v["categories"]}, "rule": {"percent": 40, "round_to": 5}, "delivery": [{"kind": "cargo", "fee_try": 90}], **gider})
    assert r.status_code == 200 and r.json()["thin"] == 5 and r.json()["worst"][0]["left"] < 0, r.text
    assert (await _bekle(cl, iid))["costs"] == {"ship": 0, "fee": 0}                      # bakmak kaydetmez
    v = await _yayinla(cl, iid, v, **gider)
    satista = lambda: {k for k, x in _ilanlar(iid).items() if x["status"] == "active"}  # noqa: E731
    assert satista() == {"K0"} and next(h for h in v["held"] if h["id"] == "thin")["count"] == 5 and len(v["thin"]) == 5
    r = await cl.post(f"/v1/jobs/{iid}/supply/loss")
    assert r.status_code == 200, r.text
    v = await _bekle(cl, iid)
    assert v["live"] == 6 and not v["held"]
    v = await _yayinla(cl, iid, v, costs={"ship": 150, "fee": 5})
    assert satista() == {"K0"}
    v = await _yayinla(cl, iid, v)                                                        # gider gondermeyen kayit yazilmis gideri silmez
    assert v["costs"] == {"ship": 150, "fee": 5} and satista() == {"K0"}
    assert (await _yayinla(cl, iid, v, costs={"ship": 0, "fee": 5}))["live"] == 6


async def test_own_texts_are_approved_once(client, ted, monkeypatch):  # noqa: F811
    """Butun urunlere metin yazilir; onaysiz sayfaya girmez, bir onayla hepsi girer, yalniz ozgun olan Google'a acilir."""
    from app.llm import client as llm
    from app.llm.base import LLMError, LLMResult
    from app.supply import texts

    ozel = {"K0": "Telefonu düşmelere karşı saran silikon kılıf, kenarları dolgun, arkası mat yüzeylidir. Düğmelerin yeri açıktır, şarj girişi kapanmaz, kılıf esneyerek takılır.",
            "K1": "Mutfak tezgâhında kullanılan kesme tahtası, bambudan yapılmıştır ve altında kaymayı önleyen ayaklar bulunur. Asmak için delik açılmıştır, elde yıkanması istenir.",
            "K2": "Çelik gövdeli termos sıcak içeceği taşımaya yarar; kapağı bardak olarak ayrılır. Ağzı geniş olduğu için içi fırçayla yıkanır, sapı yandan katlanarak saklanır.",
            "K3": "Bahçe hortumu için püskürtme başlığı, tetiği sıkınca su verir. Ucu çevrilerek suyun şekli değiştirilir, sıkıştırma halkasıyla hortuma takılır, tek elle tutulur."}
    ozel["K4"] = ozel["K3"].replace("Bahçe hortumu", "Balkon hortumu")
    ozel["K5"] = "Ürün K5 beyaz."                                                          # addan baska bilgi yok
    for k, r in ted.rows.items():
        r["name"], r["desc"] = f"Ürün {k}", ozel[k]
    cl = client
    _, iid, _ = await _katalog(cl, ted)

    class Model:
        name, tier, down, seen, asked = "deneme", 0, False, [], 0

        async def complete_json(self, system, user, *, purpose, **_):
            assert purpose == "supply_text"
            if Model.down:
                raise LLMError("kapali")
            Model.seen.append(user)
            rows = json.loads(user)["urunler"]
            if "cumleler" in rows[0]:
                out = {"kotu": {}}
            else:
                Model.asked += len(rows)
                out = {"metinler": {str(x["no"]): ozel[x["ad"].split()[-1]] + " İçeceği 99 saat korur." for x in rows}}      # 99 bilgide yok: cumle atilir
            return LLMResult(text=json.dumps(out), provider="deneme", model="m", input_tokens=1, output_tokens=1, cost_usd=0.0)
    monkeypatch.setattr(texts, "looks", lambda: False)                                    # fotografa bakmak ayri denenir (asagida)
    monkeypatch.setattr(texts, "COPIED", 2)                                               # deneme metni kaynagin aynisi; kopya denetimi test_text_checks'te
    fid = lambda: _q("SELECT id, owner_id FROM core.supply_feeds WHERE intent_id = %s", iid)[0]  # noqa: E731
    yaz = lambda: texts.write(fid()[1], fid()[0], float("inf"))  # noqa: E731
    sayfa = lambda k: _ilanlar(iid)[k]  # noqa: E731
    llm.set_provider(Model())
    try:
        Model.down = True
        assert await yaz() == 0 and not _q("SELECT 1 FROM core.supply_texts t JOIN core.supply_feeds f ON f.id = t.feed_id WHERE f.intent_id = %s AND t.state <> 'short'", iid)      # kesinti hak yemez
        Model.down = False
        assert await yaz() == 5 and await yaz() == 0 and Model.asked == 5
        hepsi = " ".join(Model.seen)
        assert ANAHTAR not in hepsi and "ornek-tedarik" not in hepsi and "101" not in hepsi      # anahtar, tedarikci ve alis fiyati gitmez
        v = await _bekle(cl, iid)
        assert {k: v["texts"][k] for k in ("total", "left", "open", "alike", "short", "used", "ask")} == {"total": 6, "left": 0, "open": 4, "alike": 1, "short": 1, "used": 0, "ask": True}
        assert "search_terms" not in sayfa("K0")
        orn = (await cl.get(f"/v1/jobs/{iid}/supply/texts")).json()["items"]
        assert len(orn) == 5 and not any("99" in x["text"] for x in orn) and sum(not x["open"] for x in orn) == 1
        cikar = next(x["id"] for x in orn if x["name"].endswith("K1"))
        r = await cl.post(f"/v1/jobs/{iid}/supply/texts", json={"ok": True, "later": False, "off": [cikar]})
        assert r.status_code == 200, r.text
        v = await _bekle(cl, iid)
        assert (v["texts"]["used"], v["texts"]["opened"], v["texts"]["ask"]) == (4, 3, False)
        benzer = [k for k in ("K3", "K4") if "search_terms" not in sayfa(k)]
        assert len(benzer) == 1 and "search_terms" not in sayfa("K1") and "search_terms" not in sayfa("K5")
        k0 = sayfa("K0")
        assert k0["text"] == ozel["K0"] and k0["search_terms"]
        html = (await cl.get(f"/is/{k0['id']}", follow_redirects=True)).text
        assert "silikon kılıf" in html and "noindex" not in html
        # bilgi degisti: metin yeni bilgiyle bagdasmiyor, yeniden yazilir ve yeniden onay ister
        ted.rows["K0"] |= {"desc": "Pamuklu battaniye tek kişiliktir, saçaklı kenarı vardır, kışın yatakta örtülür."}
        await _oku(cl, iid)
        assert await yaz() == 1
        v = await _bekle(cl, iid)
        assert v["texts"]["ask"] and v["texts"]["open"] == 1 and v["texts"]["used"] == 3
        r = await cl.post(f"/v1/jobs/{iid}/supply/texts", json={"ok": False})
        assert r.status_code == 200 and (await _bekle(cl, iid))["texts"]["used"] == 0
        assert not any("search_terms" in x for x in _ilanlar(iid).values())
        # "sonradan gelenler de": yeni urun denetimi gecince kendiliginden yayina girer
        assert (await cl.post(f"/v1/jobs/{iid}/supply/texts", json={"ok": True, "later": True})).status_code == 200
        await _bekle(cl, iid)
        ozel["K6"] = "Köpekler için ayarlanabilir göğüs tasması naylon kumaştan dikilmiştir. Tokası yandan açılır, sırt bölümünde kayış takılan metal halka bulunur, iç yüzü yumuşak dokuludur."
        ted.rows["K6"] = {"name": "Ürün K6", "cat": "Giyim > Tişört", "buy": 90, "stock": 9, "desc": ozel["K6"]}
        await _oku(cl, iid)
        assert await yaz() == 1
        worker.kick(fid()[0])
        await _bekle(cl, iid)
        assert sayfa("K6")["text"] == ozel["K6"] and sayfa("K6")["search_terms"]
        await _new_guest(cl)                                                              # baskasinin metinleri gorunmez
        assert (await cl.get(f"/v1/jobs/{iid}/supply/texts")).status_code in (403, 404)
    finally:
        llm.set_provider(None)


async def test_poor_goods_get_their_text_from_the_photo(client, ted, monkeypatch):  # noqa: F811
    """Tedarikci ad disinda bir sey yazmadiysa urunun fotografina bakilir; gorunen bilgiyle yazilan metin de onaysiz yayina girmez."""
    from app.llm import client as llm
    from app.llm.base import LLMError, LLMResult
    from app.supply import texts

    metin = {"K0": "Lacivert gövdeli el feneri, kayışından bileğe takılır ve ucunda yuvarlak cam vardır. Açma düğmesi yan yüzdedir, üzerinde 12 W yazar, arka kapağı çevrilerek açılır.",
             "K1": "Kırmızı çerçeveli masa saati üç ayak üzerinde durur, kadranında iri rakamlar bulunur. Arka yüzünde iki ayar kolu ve pil kapağı vardır, akrebi beyaz renktedir."}
    gorunen = {"K0": ["lacivert gövde, kayış", "yan yüzde açma düğmesi", "üzerinde 12 W yazısı", "yuvarlak cam", "2 yıl garanti", "www.ornek.com"], "K1": ["kırmızı çerçeve", "üç ayak", "arkada iki ayar kolu"]}
    for k, r in ted.rows.items():
        r["name"], r["desc"] = f"Ürün {k}", f"Ürün {k}"
    cl = client
    _, iid, _ = await _katalog(cl, ted)

    class Model:
        name, tier, bakti, sordu, hata = "deneme", 0, [], [], "HTTP 503"

        async def complete_json(self, system, user, *, purpose, image=None, **_):
            d = json.loads(user)
            if purpose == "supply_look":
                assert image and all(x[:2] == b"\xff\xd8" for x in image) and set(d) == {"ad", "kategori"}
                if Model.hata:
                    raise LLMError("deneme: " + Model.hata)
                k = d["ad"].split()[-1]
                Model.bakti.append(k)
                out = {"uyuyor": k in gorunen, "gorunen": gorunen.get(k, ["başka bir ürün", "mavi"])}
            elif "cumleler" in d["urunler"][0]:
                out = {"kotu": {}}
            else:
                Model.sordu += d["urunler"]
                out = {"metinler": {str(x["no"]): metin[x["ad"].split()[-1]] + " Pil ürüne dahildir." for x in d["urunler"]}}      # gorunen parcanin geldigi soylenemez
            return LLMResult(text=json.dumps(out), provider="deneme", model="m", input_tokens=1, output_tokens=1, cost_usd=0.0)
    fid = _q("SELECT id, owner_id FROM core.supply_feeds WHERE intent_id = %s", iid)[0]
    yaz = lambda: texts.write(fid[1], fid[0], float("inf"))  # noqa: E731
    durum = lambda: dict(_q("SELECT s.sku, t.state FROM core.supply_texts t JOIN core.supply_sources s ON s.listing_id = t.listing_id WHERE s.feed_id = %s", fid[0]))  # noqa: E731
    llm.set_provider(Model())
    try:
        with monkeypatch.context() as m:
            m.setattr(texts, "looks", lambda: False)
            await yaz()
        assert set(durum().values()) == {"short"} and not Model.bakti                     # bugunku canli durum
        await yaz()
        assert set(durum().values()) == {"short"}                                         # kesinti hak yemez, sonra yeniden bakilir
        Model.hata = ""
        assert await yaz() == 6 and sorted(Model.bakti) == sorted(ted.rows)
        assert durum() == {k: "ready" if k in gorunen else "short" for k in ted.rows}
        assert await yaz() == 0 and len(Model.bakti) == 6                                 # ayni fotografa ikinci kez bakilmaz
        assert "garanti" not in str(Model.sordu) and "ornek.com" not in str(Model.sordu)
        assert "search_terms" not in _ilanlar(iid)["K0"]
        v = await _bekle(cl, iid)
        assert v["texts"]["open"] == 2 and v["texts"]["ask"]
        assert (await cl.post(f"/v1/jobs/{iid}/supply/texts", json={"ok": True, "later": True})).status_code == 200
        await _bekle(cl, iid)
        a = _ilanlar(iid)
        assert a["K0"]["text"] == metin["K0"] and a["K0"]["search_terms"] and "search_terms" not in a["K2"]
    finally:
        llm.set_provider(None)


async def test_photo_texts_wait_for_a_seller_who_agreed_before_them(client, ted):  # noqa: F811
    """ "Sonradan gelenler de" onayi fotograftan yazilan metinden once verildiyse onu kapsamaz: satici bir kez gorur."""
    from app.llm import client as llm
    from app.llm.base import LLMResult
    from app.supply import texts

    for k, r in ted.rows.items():
        r["name"], r["desc"] = f"Ürün {k}", f"Ürün {k}"
    _, iid, _ = await _katalog(client, ted)
    renk = dict(zip(ted.rows, ("lacivert kadife", "turuncu çizgili", "gri örgülü", "yeşil benekli", "mor simli", "bej pütürlü"), strict=False))

    class Model:
        name, tier = "deneme", 0

        async def complete_json(self, system, user, *, purpose, **_):
            d = json.loads(user)
            if purpose == "supply_look":
                out = {"uyuyor": True, "gorunen": [renk[d["ad"].split()[-1]], "iki cep", "yuvarlak yaka"]}
            elif "cumleler" in d["urunler"][0]:
                out = {"kotu": {}}
            else:
                out = {"metinler": {str(x["no"]): " ".join(f"Bu {renk[x['ad'].split()[-1]]} parçanın {w} {renk[x['ad'].split()[-1]]} görünür." for w in ("yakası", "cebi", "kolu", "eteği", "arkası")) for x in d["urunler"]}}
            return LLMResult(text=json.dumps(out), provider="deneme", model="m", input_tokens=1, output_tokens=1, cost_usd=0.0)
    fid = _q("SELECT id, owner_id FROM core.supply_feeds WHERE intent_id = %s", iid)[0]
    onayli = lambda: _q("SELECT count(*) FILTER (WHERE ok_at IS NOT NULL), count(*) FROM core.supply_texts WHERE feed_id = %s AND state IN ('ready', 'alike')", fid[0])[0]  # noqa: E731
    kur = lambda x: _q("UPDATE core.supply_feeds SET config = config || %s::jsonb WHERE id = %s RETURNING 1", json.dumps({"texts": x}), fid[0])  # noqa: E731
    llm.set_provider(Model())
    try:
        kur({"later": True})                                                              # eski onay
        assert await texts.write(fid[1], fid[0], float("inf")) == 6
        assert onayli()[0] == 0 and onayli()[1] > 0
        _q("DELETE FROM core.supply_texts WHERE feed_id = %s RETURNING 1", fid[0])
        kur({"later": True, "look": True})
        assert await texts.write(fid[1], fid[0], float("inf")) == 6
        assert onayli()[0] == onayli()[1] > 0
    finally:
        llm.set_provider(None)


async def test_own_goods_are_shown_when_asked(client, ted):  # noqa: F811
    """ "ürünlerim": iş listesi degil, satistaki kendi urunleri; adiyla ya da turuyle daraltilir, model cagrilmaz."""
    ted.rows |= {f"T{i}": {"name": f"Çelik termos {i}", "cat": "Mutfak > Termos", "buy": 200 + i, "stock": 1000 + i} for i in range(20)}
    cl = client
    biz, iid, _ = await _katalog(cl, ted)

    async def yaz(t: str, **kw) -> tuple[str, dict]:
        r = await cl.post("/v1/chat", json={"message": t, **kw})
        assert r.status_code == 200, r.text
        r = r.json()
        return r["reply"] or "", {b["id"]: b for b in (r["screen"] or {}).get("blocks", [])}
    once = _q("SELECT count(*) FROM core.llm_calls")[0][0]
    _, b = await yaz("Ürünlerim")
    assert "26 ürünün var" in b["nav_said"]["text"] and "nav_jobs" not in b
    assert b["my_catalogs"]["items"][0]["href"] == f"/is/{iid}" and "26 ürün satışta" in b["my_catalogs"]["items"][0]["sub"]
    ilk = b["my_goods"]["items"]
    assert len(ilk) == 20 and all(x["price"].endswith("TL") and x["photo"] and "Stok" in x["sub"] for x in ilk)
    assert not any(str(100 + i) + " TL" == x["price"] for x in ilk for i in range(6))      # alis fiyati degil
    said, b = await yaz("termos ürünlerim")
    assert "20 ürünün var" in said and {x["label"][:12] for x in b["my_goods"]["items"]} == {"Çelik termos"}
    said, b = await yaz("satıştaki tişört ürünlerimi göster", intent_id=iid)                 # isin icinden de
    assert "6 ürünün var" in said and len(b["my_goods"]["items"]) == 6
    assert not _q("SELECT purpose FROM core.llm_calls ORDER BY created_at DESC LIMIT %s", _q("SELECT count(*) FROM core.llm_calls")[0][0] - once)
    assert "my_goods" not in (await yaz("fayton ürünlerim"))[1]
    await _new_guest(cl)                                                                       # baskasinin urunleri gorunmez
    _, b = await yaz("ürünlerim")
    assert "satışta ürünün yok" in b["nav_said"]["text"] and "my_goods" not in b


async def test_shared_photos_do_not_lock_each_other(client, ted, monkeypatch):  # noqa: F811
    """Ayni resimleri baska sirayla kullanan urunler ayni anda yazilinca birbirini kilitlemez; hepsi yayina girer."""
    import random

    ted.rows = {f"R{i}": {"name": f"Pamuklu tişört model {i}", "cat": "Giyim > Tişört", "buy": 100 + i, "stock": 20} for i in range(60)}
    ortak = [worker.shrink(_resim((i * 20, uuid4().int % 255, 90, 255))) for i in range(12)]

    async def resimler(urls, gate):
        async with gate:
            return random.sample(ortak, len(ortak))
    monkeypatch.setattr(worker, "_photos", resimler)
    kirik = []
    monkeypatch.setattr(worker.log, "exception", lambda *a, **_: kirik.append(a))
    _, iid, v = await _katalog(client, ted)
    assert not kirik and v["error"] is None and v["live"] == 60


async def test_one_broken_product_does_not_stop_the_catalog(client, ted, monkeypatch):  # noqa: F811
    """Tek urunun hatasi o urunu bekletir, kalanlar yayina girer; sonraki okumada o da girer."""
    eski, bozuk = worker.attributes, [True]

    def ozellik(it, *a, **k):
        if bozuk[0] and it.sku == "K2":
            raise ValueError("bozuk urun")
        return eski(it, *a, **k)
    monkeypatch.setattr(worker, "attributes", ozellik)
    _, iid, v = await _katalog(client, ted)
    assert v["error"] is None and v["live"] == 5 and "K2" not in _ilanlar(iid)
    bozuk[0] = False
    v = await _oku(client, iid)
    assert v["live"] == 6 and v["error"] is None


async def test_products_born_together_keep_their_own_page(client, ted):  # noqa: F811
    """Toplu yayinda ayni milisaniyede acilan urunler kisa kimligi paylasir: her adres kendi urununu acar."""
    _, iid, _ = await _katalog(client, ted)
    owner = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
    bas = uuid4().hex[:12]
    for n, ad in enumerate(("Çelik termos mavi", "Çelik termos kırmızı", "Bambu kesme tahtası")):
        _q("""INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, source_ref, attributes)
              SELECT %s, owner_id, kind, %s, visibility, status, source, %s, attributes || jsonb_build_object('title', %s::text, 'search_terms', '1')
                FROM core.nodes WHERE owner_id = %s AND source = 'supply' LIMIT 1 RETURNING id""", f"{bas}7{n}008000000000000000"[:32], ad, uuid4().hex, ad, owner)
    for yol, ad in (("celik-termos-mavi", "Çelik termos mavi"), ("celik-termos-kirmizi", "Çelik termos kırmızı"), ("bambu-kesme-tahtasi", "Bambu kesme tahtası")):
        r = await client.get(f"/is/{yol}-{bas}")
        assert r.status_code == 200 and f"<h1>{ad}</h1>" in r.text


def test_supplier_key_never_reaches_the_log():
    """httpx istek adresini kayda yazar; adreste bayi anahtari vardir."""
    import logging

    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


async def test_same_link_never_opens_a_second_job(client, ted):  # noqa: F811
    """Yayindaki katalogun baglantisi yeniden yapistirilinca o katalog acilir; bosta bekleyen katalog isleri kapanir."""
    cl = client
    biz, iid, _ = await _katalog(cl, ted)
    owner = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
    acik = lambda: {str(r[0]) for r in _q("SELECT f.intent_id FROM core.supply_feeds f JOIN core.intents i ON i.id = f.intent_id WHERE f.owner_id = %s AND i.state NOT IN ('closed', 'cancelled')", owner)}  # noqa: E731

    def bos() -> str:
        r = _q("""INSERT INTO core.intents (owner_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
                  SELECT owner_id, kind, 'awaiting_user', 'setup', 'Boş katalog', constraints, ttl_expires_at FROM core.intents WHERE id = %s RETURNING id""", iid)[0][0]
        _q("INSERT INTO core.supply_feeds (owner_id, intent_id) VALUES (%s, %s)", owner, r)
        return str(r)
    bos(), bos()
    r = (await cl.post("/v1/chat", json={"message": f"{ted.url}", "intent_id": iid})).json()
    assert r["intent_id"] == iid and "zaten" in r["reply"] and ANAHTAR not in str(r) and acik() == {iid}
    yarim = bos()                                                          # bos isin formuna yapistirinca da ona gecilir
    r = await cl.post(f"/v1/jobs/{yarim}/supply/links", json={"links": ted.url})
    assert r.status_code == 200 and r.json() == {"moved": iid} and acik() == {iid}
    yarim = bos()                                                          # yeni tedarikci: bekleyen bos is kullanilir
    yeni = f"https://oteki-toptan.com/urun.xml?key={ANAHTAR}{uuid4().hex}"
    r = (await cl.post("/v1/chat", json={"message": yeni})).json()
    assert r["intent_id"] == yarim and r["reply"] is None and acik() == {iid, yarim}
    assert (await _bekle(cl, iid))["live"] == 6
    await _new_guest(cl)                                                   # baskasinin baglantisi: katalogunu ele vermez
    r = (await cl.post("/v1/chat", json={"message": ted.url})).json()
    assert r["intent_id"] != iid and "başka bir hesapta" in (await cl.get(f"/v1/jobs/{r['intent_id']}/supply")).json()["error"]


async def test_unused_photos_go_and_a_stuck_sweep_never_blocks_the_catalog(client, ted, monkeypatch, caplog):  # noqa: F811
    """122: yalniz hicbir urunde kalmayan eski resim silinir. Temizlik ya da katalogun kendisi takilirsa birakilir; saatlerce
    surup sonraki calismalarla ust uste binmez."""
    cl = client
    _, iid, _ = await _katalog(cl, ted)
    fid, owner = _q("SELECT id, owner_id FROM core.supply_feeds WHERE intent_id = %s", iid)[0]
    resim = lambda: {str(r[0]) for r in _q("SELECT id FROM core.page_images WHERE intent_id = %s", iid)}  # noqa: E731
    urunde = {p for a in _ilanlar(iid).values() for p in a["photos"]}
    ekle = lambda n, yas: str(_q("""INSERT INTO core.page_images (owner_id, intent_id, kind, body, sha, created_at)
        VALUES (%s, %s, 'photo', %s, sha256(%s), now() - %s::interval) RETURNING id""", owner, iid, n * 200, n * 200, yas)[0][0])  # noqa: E731
    eski, yeni = ekle(b"e", "2 hours"), ekle(b"y", "1 minute")
    _q("UPDATE core.page_images SET created_at = now() - interval '2 hours' WHERE id = ANY(%s::uuid[])", list(urunde))
    await worker._sweep(owner, fid)
    assert resim() == urunde | {yeni} and eski not in resim()

    # Bitmeyen temizlik: sinirda birakilir, katalog yine isini bitirir
    _q("ALTER FUNCTION core.supply_photos_sweep(uuid) RENAME TO supply_photos_sweep_asil")
    _q("""CREATE FUNCTION core.supply_photos_sweep(p_feed uuid) RETURNS integer LANGUAGE plpgsql AS
          $$ BEGIN PERFORM pg_sleep(30); RETURN 0; END $$""")
    monkeypatch.setattr(worker, "SWEEP", "200ms")
    try:
        v = await _oku(cl, iid)
        assert v["state"] == "live" and v["error"] is None
        # Katalogun butun sirasi takilirsa: sorgu durur, gorev cikar
        monkeypatch.setattr(worker, "SWEEP", "30s")
        monkeypatch.setattr(worker, "HARD", 1.0)
        _q("UPDATE core.supply_feeds SET due_at = now(), locked_at = NULL WHERE id = %s", fid)
        assert await asyncio.wait_for(worker.run(fid), 10) == 0
        assert _q("SELECT count(*) FROM pg_stat_activity WHERE state = 'active' AND query LIKE 'SELECT core.supply_photos_sweep%%' AND pid <> pg_backend_pid()")[0][0] == 0
    finally:
        _q("DROP FUNCTION core.supply_photos_sweep(uuid)")
        _q("ALTER FUNCTION core.supply_photos_sweep_asil(uuid) RENAME TO supply_photos_sweep")
