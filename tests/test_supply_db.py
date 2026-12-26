"""Tedarikci katalogu uctan uca (Anayasa 13.19; 116): baglanti gizli kalir, urunler onaydan sonra ilan olur, stok ve fiyat
dosyayi izler, supheli degisiklik saticiyi bekler, siparis tedarikciye iletilir, is kapaninca her sey yayindan kalkar."""
import asyncio
import json
import io
from uuid import uuid4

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
            <Aciklama><![CDATA[<p>Yumuşak dokulu.</p>]]></Aciklama></Urun>""" for k, r in self.rows.items())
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
def ted(monkeypatch) -> Tedarikci:
    t = Tedarikci()
    monkeypatch.setattr(feed, "fetch", t.fetch)
    return t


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
    assert x["state"] == "empty" and "başka bir katalogda" in x["error"]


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
        assert next(c for c in v["categories"] if c["name"] == "Küpe") == {"name": "Küpe", "count": 1, "type": next(k for k, x in ad.items() if x.startswith("Takı")), "on": True}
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
    assert f["supplier"] == {"host": "bayi.ornek-tedarik.com", "sku": "K0"} and "stok kodu: K0" in str(f["screen"])      # sahibi nereden geldigini gorur
    await _new_guest(cl)
    x = await cl.get(f"/v1/listings/{k['id']}")
    assert x.status_code == 200 and x.json()["listing"]["own_intent_id"] is None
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
    mine = str((await cl.get("/v1/orders")).json())
    assert "supply" not in mine and "K0" not in mine               # alici tedarikciyi gormez
    assert (await cl.get(f"/v1/orders/{oid}/supplier")).status_code == 404

    await _as(cl, biz)
    v = await _bekle(cl, iid)
    o = next(x for x in v["orders"] if x["id"] == oid)
    assert o["supply"] == {"sent_at": None, "can_send": True}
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
    assert "supply" not in str((await cl.get("/v1/orders")).json())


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
    assert (await yaz("kârı %45 yap"))["pick"]["rule"] == {"percent": 45}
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
