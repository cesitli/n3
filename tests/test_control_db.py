"""Kisi kendi islerini sohbetten bulur ve yonetir (Sozlesmeler 1.12): isin gercek durumu ve o an yapilabilecekler sohbete gelir,
islem onayla yapilir. Model yalniz isi ve islemi secer; gecersiz, baskasinin ya da sorulmamis islem cekirdekte durur."""
import json

import psycopg
import pytest

from app import ratelimit
from app.agent import control
from app.llm import client as llm
from app.llm.base import LLMResult
from app.llm.fake import FakeProvider
from app.supply import worker
from tests.test_booking_db import SETUP, _as, _new_guest
from tests.test_flow_db import ADMIN, client as _client  # noqa: F401
from tests.test_order_address_db import _q
from tests.test_seller_orders_db import client  # noqa: F401
from tests.test_supply_db import _ac, _bekle, _ilanlar, _katalog, _oku, ted  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")


class Vekil(FakeProvider):
    """Kisinin sozunu anlayan model: SEC[mesaj] -> (basliktaki soz, yap); girdide ne gordugu gelen'de durur."""
    def __init__(self, sec: dict):
        super().__init__()
        self.sec, self.gelen = sec, {}

    async def complete_json(self, system, user, *, purpose, **kw):
        c = json.loads(user.split("\n\nOnceki")[0]) if purpose == "converse" else {}
        t = c.get("yeni_mesaj") or c.get("ilk_cumle")
        if t not in self.sec:
            return await super().complete_json(system, user, purpose=purpose, **kw)
        self.gelen[t] = c
        d = {"reply": "Hemen yapıyorum.", "kind": "smalltalk", "card": None, **self.sec[t]}
        if ad := d.pop("is", None):
            d["devam"] = next((j["no"] for j in c.get("acik_isler") or [] if ad in j["baslik"]), None)
        return LLMResult(text=json.dumps(d), provider=self.name, model="d")


@pytest.fixture
def vekil():
    def kur(sec: dict) -> Vekil:
        llm.set_provider(v := Vekil(sec))
        return v
    yield kur
    llm.set_provider(None)


async def _yaz(cl, t: str, **kw) -> dict:
    ratelimit.reset()
    r = await cl.post("/v1/chat", json={"message": t, **kw})
    assert r.status_code == 200, r.text
    r = r.json()
    r["job"] = next((b for b in (r["screen"] or {}).get("blocks", []) if b["type"] == "job"), None)
    return r


def _is(owner, kind: str, faz: str, ilk: str, *, yayinda: bool = False, **c) -> str:
    """Kisinin bir isi; yayinda ise ilaniyla."""
    with psycopg.connect(ADMIN, autocommit=True) as d:
        if yayinda:
            c["listing_id"] = str(d.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes) VALUES (%s, 'listing', %s, 'public', 'active', 'user',
                                               '{"side": "supply", "expires_at": "2099-01-01T00:00:00Z"}') RETURNING id""", (owner, ilk)).fetchone()[0])
        return str(d.execute("""INSERT INTO core.intents (owner_id, role_edge_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
                                SELECT %s, (SELECT id FROM core.edges WHERE owner_id = %s AND role = 'holds_role' LIMIT 1), %s, 'awaiting_user', %s, %s, %s, now() + interval '30 days' RETURNING id""",
                             (owner, owner, kind, faz, ilk, json.dumps({"first_message": ilk, "answers": [{"id": "a", "label": "Konu", "value": "x"}], **c}))).fetchone()[0])


def _ben(iid: str):
    return _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]


async def test_upload_is_found_and_run_from_chat(client, ted, vekil):  # noqa: F811
    """Toplu yukleme: okunurken, okununca ve satistayken ne durumda oldugu sohbette yazar; durdurma ve surdurme oradan yapilir."""
    cl, kisa = client, "Tedarikçi ürünleri"
    v = vekil({"xml yüklemem ne durumda": {"is": kisa, "yap": "durum"}, "kaç ürün geldi xml'den": {"is": kisa, "yap": "durum"}, "satışı durdur": {"is": kisa, "yap": "satisi_durdur"},
               "evet": {"onay": True}, "satışa devam": {"is": kisa, "yap": "surdur"}, "yenile": {"is": kisa, "yap": "yenile"}, "işi kapat": {"is": kisa, "yap": "kapat"},
               "kârı yüzde 55 yap": {"is": kisa, "yap": "degistir"}})
    _, iid = await _ac(cl, ted)
    await _bekle(cl, iid)
    r = await _yaz(cl, "xml yüklemem ne durumda")
    assert r["intent_id"] is None and r["resume"] is None and "6 ürün okundu" in r["reply"] and r["job"]["intent_id"] == iid
    assert [o["id"] for o in r["job"]["ops"]] == ["urun_sec", "urunlere_bak", "kapat"] and r["job"]["ops"][0]["open"]
    gor = next(j for j in v.gelen["xml yüklemem ne durumda"]["acik_isler"] if kisa in j["baslik"])
    assert "XML" in gor["ne"] and "6 ürün okundu" in gor["durum"] and gor["yapilabilir"] == ["urun_sec", "urunlere_bak", "rol_degistir", "kapat"]
    assert "6 ürün okundu" in (await _yaz(cl, "kaç ürün geldi xml'den"))["reply"]          # katalogu olanin sozu yeni is acmaz, kataloga goturmez
    # henuz satista degil: istenen islem gecersiz, yapilmis gibi soylenmez
    r = await _yaz(cl, "satışı durdur")
    assert r["job"].get("ask") is None and "henüz satışta değil" in r["reply"] and "Hemen" not in r["reply"]

    assert (await cl.post(f"/v1/jobs/{iid}/control/kapat")).status_code == 200

    _, iid, _ = await _katalog(cl, ted)
    satista = lambda: _q("SELECT count(*) FROM core.nodes WHERE source = 'supply' AND status = 'active' AND attributes #>> '{supply,job}' = %s", iid)[0][0]  # noqa: E731
    r = await _yaz(cl, "xml yüklemem ne durumda")
    n = satista()
    assert n and f"{n} ürün satışta" in r["reply"] and {"k": "Satışta", "v": str(n)} in r["job"]["rows"]
    alis = {str(x["buy"]) for x in ted.rows.values()}
    assert not alis & {str(x.get("v")) for x in r["job"]["rows"]} and ted.url not in json.dumps(v.gelen, ensure_ascii=False)
    r = await _yaz(cl, "kârı yüzde 55 yap")                                                       # ana ekrandan soylenen, katalogun formunda isaretli acilir
    assert r["resume"]["intent_id"] == iid and r["resume"]["pick"]["rule"] == {"percent": 55} and "55" in r["reply"] and satista() == n
    r = await _yaz(cl, "satışı durdur")
    assert r["job"]["ask"] == "satisi_durdur" and f"{n} ürün" in r["reply"] and satista() == n     # once sorar
    r = await _yaz(cl, "evet")
    assert "durdurdum" in r["reply"] and r["job"]["done"] and satista() == 0 and "surdur" in [o["id"] for o in r["job"]["ops"]]
    r = await _yaz(cl, "evet")                                                                     # sorulmamis onay hicbir sey yapmaz
    assert r["job"] is None
    r = await cl.post(f"/v1/jobs/{iid}/control/satisi_durdur")                                     # eskimis kart
    assert r.status_code == 409
    r = await cl.post(f"/v1/jobs/{iid}/control/surdur")
    assert r.status_code == 200 and r.json()["screen"]["blocks"][0]["running"]
    await _bekle(cl, iid)
    assert satista() == n
    okuma = _q("SELECT read_at FROM core.supply_feeds WHERE intent_id = %s", iid)[0][0]
    r = await _yaz(cl, "yenile")                                                                   # geri alinacak bir sey yok: sormadan yapar
    assert r["job"].get("ask") is None and "yeniden okuyorum" in r["reply"]
    await _bekle(cl, iid)
    assert _q("SELECT read_at FROM core.supply_feeds WHERE intent_id = %s", iid)[0][0] > okuma
    # kapatmak geri alinmaz: yaziyla "evet" yetmez
    assert (await _yaz(cl, "işi kapat"))["job"]["ask"] == "kapat"
    r = await _yaz(cl, "evet")
    assert "dokunarak" in r["reply"] and satista() == n
    r = await cl.post(f"/v1/jobs/{iid}/control/kapat")
    assert r.status_code == 200 and r.json()["screen"] is None and satista() == 0
    assert (await cl.get(f"/v1/jobs/{iid}/control")).status_code == 404


async def test_single_products_from_chat(client, ted, vekil):  # noqa: F811
    """Tek urun: adiyla bulunur, neden satista olmadigi yazar; cekilen urun katalog yenilense de geri gelmez, geri koyunca gelir."""
    cl, kisa = client, "Tedarikçi ürünleri"
    ted.rows["K0"]["name"], ted.rows["K1"]["name"] = "Çelik termos kırmızı", "Çelik termos mavi"
    ted.rows["K2"].update(name="Cam bardak", stock=0)
    v = vekil({"termosum satışta mı": {"is": kisa, "yap": "urunlere_bak", "urun": "termos"}, "bardak neden satışta değil": {"yap": "urunlere_bak", "urun": "bardak"},
               "kırmızı termosu satıştan çek": {"is": kisa, "yap": "urunu_cek", "urun": "kırmızı termos"}, "evet": {"onay": True}, "termosları çek": {"yap": "urunu_cek", "urun": "termoslar"},
               "termosları geri koy": {"yap": "urunu_koy", "urun": "termos"}, "uzay gemisini çek": {"yap": "urunu_cek", "urun": "uzay gemisi"}, "şunu çek": {"yap": "urunu_cek"}})
    _, iid, _ = await _katalog(cl, ted)
    blok = lambda r: r["screen"]["blocks"][0]  # noqa: E731
    acik = lambda: {k for k, x in _ilanlar(iid).items() if x["status"] == "active"}  # noqa: E731
    hepsi = acik()
    assert hepsi == {"K0", "K1", "K3", "K4", "K5"}

    r = await _yaz(cl, "termosum satışta mı")
    assert {x["sku"] for x in blok(r)["rows"]} == {"K0", "K1"} and {x["state"] for x in blok(r)["rows"]} == {"on"} and "2 tanesi satışta" in r["reply"] and not blok(r)["change"]
    assert not {str(x["buy"]) for x in ted.rows.values()} & {w for x in blok(r)["rows"] for w in f"{x['note']} {x['price']}".split()}      # alis fiyati gorunmez
    assert "stoğu" in (await _yaz(cl, "bardak neden satışta değil"))["reply"].lower()
    assert "urunu_cek" in v.gelen["bardak neden satışta değil"]["acik_isler"][0]["yapilabilir"]

    r = await _yaz(cl, "kırmızı termosu satıştan çek")
    assert blok(r)["change"] == [{"job": iid, "sku": "K0"}] and "Çelik termos kırmızı" in r["reply"] and acik() == hepsi       # once sorar
    r = await _yaz(cl, "evet")
    assert "çekildi" in r["reply"] and blok(r)["rows"][0]["state"] == "off" and acik() == hepsi - {"K0"}
    ted.rows["K0"]["buy"] = 90
    await _oku(cl, iid)
    assert acik() == hepsi - {"K0"} and (await cl.get(f"/v1/jobs/{iid}/control")).json()["screen"]["blocks"][0]["rows"]
    assert any("sen çektin" in x["k"] for x in (await cl.get(f"/v1/jobs/{iid}/control")).json()["screen"]["blocks"][0]["rows"])

    r = await _yaz(cl, "termosları çek")                       # yalniz satista olan degisir
    assert blok(r)["change"] == [{"job": iid, "sku": "K1"}]
    r = await _yaz(cl, "termosları geri koy")
    assert blok(r)["change"] == [{"job": iid, "sku": "K0"}] and blok(r)["on"]
    assert "konuyor" in (await _yaz(cl, "evet"))["reply"]
    await _bekle(cl, iid)
    assert acik() == hepsi

    assert "bulamadım" in (r := await _yaz(cl, "uzay gemisini çek"))["reply"] and r["screen"] is None
    r = await _yaz(cl, "şunu çek")                             # hangisi oldugu soylenmedi: secilir, kendiliginden hicbir sey olmaz
    assert blok(r)["rows"] and not blok(r)["change"] and (await _yaz(cl, "evet"))["reply"] and acik() == hepsi
    r = await cl.post("/v1/goods", json={"items": [{"job": iid, "sku": "K3"}, {"job": iid, "sku": "K4"}], "on": False})
    assert r.status_code == 200 and "2 ürün" in r.json()["reply"] and acik() == hepsi - {"K3", "K4"}
    assert (await cl.get(f"/v1/goods?job={iid}")).json()["screen"]["blocks"][0]["total"] == 6

    await _new_guest(cl)                                       # baskasinin urununa dokunulmaz
    assert (await cl.get(f"/v1/goods?job={iid}")).json()["screen"] is None
    await cl.post("/v1/goods", json={"items": [{"job": iid, "sku": "K5"}], "on": False})
    assert "K5" in acik()


async def test_failed_read_says_why(client, ted):  # noqa: F811
    """Dosya okunamadiysa nedeni ve sirada ne oldugu islerde, kartta ve ana ekranda durur."""
    _, iid = await _ac(client, ted)
    await _bekle(client, iid)
    _q("UPDATE core.supply_feeds SET state = 'reading', error = 'Bağlantının sitesi bulunamadı.', due_at = now() + interval '9 minutes' WHERE intent_id = %s", iid)
    j = next(j for j in (await client.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == iid)
    assert "sitesi bulunamadı" in j["status"] and j["tell"] and not j["running"]
    b = (await client.get(f"/v1/jobs/{iid}/control")).json()["screen"]["blocks"][0]
    assert "sitesi bulunamadı" in b["status"] and b["ops"][0]["id"] == "baglanti" and any(r["k"] == "Sıradaki okuma" for r in b["rows"])
    _q("UPDATE core.supply_feeds SET due_at = now(), error = NULL WHERE intent_id = %s", iid)
    j = next(j for j in (await client.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == iid)
    assert "okunuyor" in j["status"] and j["running"]


async def test_any_job_is_managed_the_same_way(client, vekil):  # noqa: F811
    """Ilan, talep, teklif, arsiv: hepsi ayni yoldan. Hangi is oldugu anlasilmazsa sorulur; baskasinin isine dokunulmaz."""
    cl = client
    vekil({"bisikleti yayından kaldır": {"is": "Bisiklet", "yap": "yayindan_kaldir"}, "ilanımı yayından kaldır": {"yap": "yayindan_kaldir"}, "salona teklif geldi mi": {"is": "Salon", "yap": "durum"},
           "teklifleri göster bakayım": {"is": "Salon", "yap": "teklifler"}, "kaldır onu": {"is": "Kitaplık", "yap": "yayindan_kaldir"}, "satışı sürdür": {"yap": "surdur"}})
    biz = await _new_guest(cl)
    await _yaz(cl, "Evimi boyatmak istiyorum")
    me = _q("SELECT owner_id FROM core.intents ORDER BY created_at DESC LIMIT 1")[0][0]
    bis = _is(me, "sell_asset", "awaiting_quotes", "Bisikletimi satıyorum", yayinda=True)
    sal = _is(me, "get_service", "awaiting_quotes", "Salonumu boyatmak", yayinda=True)
    _is(me, "buy", "pick_providers", "Kitaplık almak")
    _q("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
          VALUES (%s, %s, 'provider', 'magic_link', 'inbound', 'quote_submitted', '{"answers": {"price": {"value": "12500"}}}')""", me, sal)
    r = await _yaz(cl, "salona teklif geldi mi")
    assert "1 teklif geldi" in r["reply"] and "12.500" in r["job"]["rows"][0]["v"] and r["job"]["ops"][0]["id"] == "teklifler"
    r = await _yaz(cl, "teklifleri göster bakayım")
    assert r["resume"] == {"intent_id": sal, "title": "Salonumu boyatmak", "role": r["resume"]["role"], "go": True}
    r = await _yaz(cl, "ilanımı yayından kaldır")                                     # iki is uyuyor
    liste = r["screen"]["blocks"][0]["items"]
    assert {x["job"] for x in liste} == {bis, sal} and {x["op"] for x in liste} == {"yayindan_kaldir"} and "Hangi" in r["reply"]
    b = (await cl.get(f"/v1/jobs/{bis}/control?op=yayindan_kaldir")).json()["screen"]["blocks"][0]
    assert b["ask"] == "yayindan_kaldir"
    r = await _yaz(cl, "bisikleti yayından kaldır")
    assert r["job"]["ask"] == "yayindan_kaldir"
    r = await cl.post(f"/v1/jobs/{bis}/control/yayindan_kaldir")
    assert r.status_code == 200 and "yayindan_kaldir" not in [o["id"] for o in r.json()["screen"]["blocks"][0]["ops"]]
    j = next(j for j in (await cl.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == bis)
    assert not j["listed"] and "İlanın yayında" not in j["status"]                    # yayindan kalkan ilan yayinda yazmaz
    r = await _yaz(cl, "kaldır onu")                                                  # yayinda olmayan is: durumu gorunur, islem yapilmaz
    assert r["job"].get("ask") is None and r["job"]["name"] == "Kitaplık almak"
    r = await _yaz(cl, "satışı sürdür")                                               # uyan isi yok: yapilmis gibi soylenmez
    assert "bulamadım" in r["reply"] and r["job"] is None
    await _new_guest(cl)
    assert (await cl.get(f"/v1/jobs/{sal}/control")).status_code == 404
    assert (await cl.post(f"/v1/jobs/{sal}/control/kapat")).status_code == 404
    await _as(cl, biz)
    assert (await cl.post(f"/v1/jobs/{sal}/control/kapat")).status_code == 200
    assert _q("SELECT state FROM core.intents WHERE id = %s", sal)[0][0] in ("closed", "cancelled")


async def test_own_page_and_its_requests(client, vekil):  # noqa: F811
    """Isletme sayfasi: gelen randevu onay dugmeleriyle ayni yerde gorunur; sayfa sohbetten yayindan kaldirilir."""
    cl = client
    vekil({"sayfam ne durumda": {"is": "Kuaför", "yap": "durum"}, "sayfamı kapat": {"is": "Kuaför", "yap": "sayfa_kaldir"}})
    biz = await _new_guest(cl)
    jid = (await _yaz(cl, "Kuaför salonum için randevu vereceğim"))["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    await _new_guest(cl)
    days = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).json()["days"]
    day = days[-1]["date"] if isinstance(days[-1], dict) else days[-1]
    slots = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()["slots"]
    r = await cl.post(f"/v1/listings/{lid}/book", json={"services": ["Saç kesimi"], "day": day, "time": next(x["time"] for x in slots if x["free"]), "name": "Ayşe",
                                                        "phone": "0532 111 22 33", "consent": True})
    assert r.status_code == 200, r.text
    await _as(cl, biz)
    r = await _yaz(cl, "sayfam ne durumda")
    istek = next(b for b in r["screen"]["blocks"] if b["type"] == "booking_requests")
    assert len(istek["data"]) == 1 and istek["data"][0]["status"] == "pending" and "sayfa_kaldir" in [o["id"] for o in r["job"]["ops"]]
    assert (await _yaz(cl, "sayfamı kapat"))["job"]["ask"] == "sayfa_kaldir"
    r = await cl.post(f"/v1/jobs/{jid}/control/sayfa_kaldir")
    assert r.status_code == 200 and [o["id"] for o in r.json()["screen"]["blocks"][0]["ops"]] == ["sayfa_kur", "kapat"]
    assert (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).status_code == 404


async def test_old_jobs_stay_reachable(client, vekil):  # noqa: F811
    """Cok isi olanin eski isi de adiyla ya da yayindaysa modele gider; Arsiv'deki is adiyla bulunup geri alinir."""
    cl = client
    v = vekil({"keman ne oldu": {"is": "Keman", "yap": "durum"}, "çadır geri gelsin": {"is": "Çadır", "yap": "geri_al"}})
    await _new_guest(cl)
    await _yaz(cl, "Evimi boyatmak istiyorum")
    me = _q("SELECT owner_id FROM core.intents ORDER BY created_at DESC LIMIT 1")[0][0]
    kem, yay, cad = _is(me, "sell_asset", "pick_providers", "Keman satmak"), _is(me, "sell_asset", "awaiting_quotes", "Dolap satmak", yayinda=True), _is(me, "buy", "collect", "Çadır almak")
    for i in range(24):
        _is(me, "buy", "pick_providers", f"Eşya {i} almak")
    with psycopg.connect(ADMIN, autocommit=True) as d:
        d.execute("ALTER TABLE core.intents DISABLE TRIGGER USER")
        d.execute("UPDATE core.intents SET updated_at = now() - interval '40 days' WHERE id = ANY(%s::uuid[])", ([kem, yay, cad],))
        d.execute("ALTER TABLE core.intents ENABLE TRIGGER USER")
    r = await _yaz(cl, "keman ne oldu")
    assert r["job"]["intent_id"] == kem
    isler = v.gelen["keman ne oldu"]["acik_isler"]
    assert len(isler) == control.MODEL_JOBS and any("Dolap" in j["baslik"] for j in isler)
    r = await _yaz(cl, "çadır geri gelsin")
    assert r["job"]["intent_id"] == cad and "geri aldım" in r["reply"]
    assert cad in {j["intent_id"] for j in (await cl.get("/v1/jobs")).json()["jobs"]}


def _rol(owner, name: str, label: str, *, status: str = "active", hassas: bool = False) -> str:
    with psycopg.connect(ADMIN, autocommit=True) as d:
        n = d.execute("INSERT INTO core.nodes (owner_id, kind, name, attributes) VALUES (%s, 'role', %s, %s) RETURNING id", (owner, name, json.dumps({"label": label, "sensitive": hassas}))).fetchone()[0]
        return str(d.execute("INSERT INTO core.edges (owner_id, source_id, target_id, role, status) VALUES (%s, %s, %s, 'holds_role', %s) RETURNING id", (owner, owner, n, status)).fetchone()[0])


def _rolu(iid: str) -> str:
    return _q("SELECT r.name FROM core.intents i JOIN core.edges e ON e.id = i.role_edge_id JOIN core.nodes r ON r.id = e.target_id WHERE i.id = %s", iid)[0][0]


async def test_job_opens_in_the_chosen_role_and_moves(client, ted, vekil):  # noqa: F811
    """Baglanti yapistirilinca acilan is secili roldedir; yanlis rolde duran is sohbetten ya da karttan tasinir, urunleri de o rolun olur."""
    cl, kisa = client, "Tedarikçi ürünleri"
    vekil({"xml işini işletme rolüme taşı": {"is": kisa, "yap": "rol_degistir", "role": "işletme"}, "bu işin rolünü değiştir": {"is": kisa, "yap": "rol_degistir"},
           "danışman rolüme taşı": {"is": kisa, "yap": "rol_degistir", "role": "Danışman"}, "bunu işletme rolüme taşı": {"is": kisa, "yap": "rol_degistir", "role": "İşletme"}})
    _, iid, _ = await _katalog(cl, ted)
    me = _ben(iid)
    assert _rolu(iid) == "personal"
    r = await _yaz(cl, "bu işin rolünü değiştir")                               # baska rolu yok: soylenir, dugme cikmaz
    assert "başka bir rolün yok" in r["reply"] and "rol_degistir" not in [o["id"] for o in r["job"]["ops"]]
    kenar = _rol(me, "isletme", "İşletme")
    _rol(me, "saglik", "Hasta", hassas=True)
    # ayni baglanti isletme roluyle yapistirilinca ikinci is acilmaz, nerede durdugu ve nasil tasinacagi soylenir
    r = await _yaz(cl, f"{ted.url}", role="isletme")
    assert r["intent_id"] == iid and "Kişisel" in r["reply"] and "İşletme rolüme taşı" in r["reply"] and ted.url not in json.dumps(r)
    r = await _yaz(cl, "danışman rolüme taşı")                                  # onda olmayan rol: rolleri secenek olarak gelir
    assert r["job"]["ask"] == "rol_degistir" and [x["label"] for x in r["job"]["roles"]] == ["İşletme"] and _rolu(iid) == "personal"
    eski = {a["role_ref"] for a in _ilanlar(iid).values()}
    r = await _yaz(cl, "xml işini işletme rolüme taşı")
    assert "“İşletme” rolüne taşıdım" in r["reply"] and r["job"]["role"] == "İşletme" and _rolu(iid) == "isletme"
    await _bekle(cl, iid)
    ilan = [a for a in _ilanlar(iid).values() if a["status"] == "active"]
    assert ilan and {a["role_label"] for a in ilan} == {"İşletme"} and not eski & {a["role_ref"] for a in ilan}
    assert (await cl.post(f"/v1/jobs/{iid}/role", json={"role": "saglik"})).status_code == 409      # hassas rol, olmayan rol, simdiki rol
    assert (await cl.post(f"/v1/jobs/{iid}/role", json={"role": "yok"})).status_code == 409
    assert (await cl.post(f"/v1/jobs/{iid}/role", json={"role": "isletme"})).status_code == 409
    r = await cl.post(f"/v1/jobs/{iid}/role", json={"role": "personal"})        # geri tasinir
    assert r.status_code == 200 and _rolu(iid) == "personal"
    # icinden yazilan soz de tasir; olagan isin ilani da rolunu degistirir
    r = await _yaz(cl, "bunu işletme rolüme taşı", intent_id=iid)
    assert _rolu(iid) == "isletme" and r["intent_id"] == iid
    satis = _is(me, "sell", "waiting_match", "Bisiklet satmak", yayinda=True)
    r = await cl.post(f"/v1/jobs/{satis}/role", json={"role": "isletme"})
    assert r.status_code == 200, r.text
    assert _q("SELECT n.attributes ->> 'role_label' FROM core.nodes n JOIN core.intents i ON (i.constraints ->> 'listing_id')::uuid = n.id WHERE i.id = %s", satis)[0][0] == "İşletme"
    # yeni katalog: secili rolde acilir; oneri halindeki rol de secilince kullanilir
    _q("UPDATE core.edges SET status = 'proposed' WHERE id = %s", kenar)
    assert (await cl.post(f"/v1/jobs/{iid}/control/kapat")).status_code == 200
    r = await _yaz(cl, f"ürünlerim {ted.url}", role="isletme")
    assert r["intent_id"] != iid and _rolu(r["intent_id"]) == "isletme" and r["reply"] is None
    assert (await cl.post(f"/v1/jobs/{r['intent_id']}/control/kapat")).status_code == 200
    r = await _yaz(cl, f"ürünlerim {ted.url}")                                  # rol secmediyse hangi rolde oldugu soylenir
    assert _rolu(r["intent_id"]) == "personal" and "Kişisel" in r["reply"]
    # baskasinin isi tasinamaz
    await _new_guest(cl)
    assert (await cl.post(f"/v1/jobs/{r['intent_id']}/role", json={"role": "personal"})).status_code == 404


async def test_waiting_texts_are_approved_from_chat(client, ted, vekil):  # noqa: F811
    """"Onayla": onay bekleyen ozgun metinler sohbette ornekleriyle gorunur, "evet" ile yayinlanir."""
    cl, kisa = client, "Tedarikçi ürünleri"
    v = vekil({"onayla": {"is": kisa, "yap": "metin_onayla"}, "evet": {"onay": True}, "tekrar başlat": {"is": kisa, "yap": "durum"}})
    _, iid, _ = await _katalog(cl, ted)
    r = await _yaz(cl, "onayla", intent_id=iid)                                 # bekleyen metin yok: yapilmis gibi soylenmez
    assert r["job"].get("ask") is None and "metin_onayla" not in [o["id"] for o in r["job"]["ops"]] and "Hemen" not in r["reply"]
    fid = _q("SELECT id FROM core.supply_feeds WHERE intent_id = %s", iid)[0][0]
    ids = [a["id"] for a in _ilanlar(iid).values() if a["status"] == "active"][:3]
    for i, x in enumerate(ids):
        _q("""INSERT INTO core.supply_texts (listing_id, feed_id, src, state, body) VALUES (%s, %s, 'x', %s, %s)
              ON CONFLICT (listing_id) DO UPDATE SET state = excluded.state, body = excluded.body, ok_at = NULL""", x, fid, "alike" if i == 2 else "ready", "Pamuklu kumaştan dikilmiş, günlük kullanıma uygun ürün. " * 5)
    r = await _yaz(cl, "onayla", intent_id=iid)
    k = {x["k"]: x.get("v") for x in r["job"]["rows"]}
    assert r["job"]["ask"] == "metin_onayla" and "3 ürünün özgün metni" in r["reply"] and k["Onayını bekleyen özgün metin"] == "3"
    assert sum("Pamuklu" in (x or "") for x in k.values()) >= 1 and all(len(x or "") <= 200 for x in k.values())
    assert "özgün metin" in next(j for j in v.gelen["onayla"]["acik_isler"] if kisa in j["baslik"])["durum"]
    onayli = lambda: _q("SELECT count(*) FROM core.supply_texts WHERE feed_id = %s AND ok_at IS NOT NULL", fid)[0][0]  # noqa: E731
    assert onayli() == 0
    r = await _yaz(cl, "evet", intent_id=iid)
    assert "onayladın" in r["reply"] and onayli() == 3 and "metin_onayla" not in [o["id"] for o in r["job"]["ops"]]


def test_book_is_whole():
    """Sozluk: anahtarlar tektir, her islemin karsiligi vardir, geri alinmayan islem sorulur; kosullar taninan isaretlerdir."""
    known = {"catalog", "empty", "setup", "live", "paused", "busy", "jump", "drop", "thin", "texts", "read", "page", "archived", "listed", "quotes", "matched", "asks", "can_list"}
    cs = control.controls()
    assert len({c["key"] for c in cs}) == len(cs)
    for c in cs:
        assert [bool(c.get("open")), c.get("run") in control.RUN, c.get("goods") in ("look", "off", "on"), bool(c.get("role"))].count(True) == 1 and (not c.get("run") or c["done"]), c["key"]
        assert not c.get("final") or c.get("ask")
        assert {*(c.get("if") or ()), *(c.get("not") or ())} <= known
    assert worker.EVERY.total_seconds() == 3600          # "saatte bir yenilenir" cumlesi


async def test_katalogda_kapat_pencereyi_iptal_isi_kapatir(client, ted):  # noqa: F811
    """Yayindaki katalogda "kapat" urun aramasi degildir: pencere kapanir, satis surer. "iptal" sorar, evet denince kapatir."""
    cl = client
    _, iid, _ = await _katalog(cl, ted)
    satista = lambda: sum(x["status"] == "active" for x in _ilanlar(iid).values())  # noqa: E731
    n = satista()
    for soz in ("Kapat", "kapat"):
        r = await _yaz(cl, soz, intent_id=iid)
        assert r["leave"] and r["screen"] is None and "yayında kalıyor" in r["reply"] and satista() == n > 0
    r = await _yaz(cl, "iptal", intent_id=iid)
    assert r["ask_close"] and "Satıştaki" in r["reply"] and satista() == n
    r = await _yaz(cl, "evet", intent_id=iid)
    assert r["closed"] and satista() == 0
    r = await _yaz(cl, "kapat")                                                # ana ekranda da arama sayilmaz
    assert r["screen"] is None or all(b["type"] != "results" for b in r["screen"]["blocks"])


async def test_son_pencereyi_ac_gercekten_acar(client, vekil):
    """"Açıyorum" demek yetmez: son bakilan kayit doner, ekran onu acar. Baskasinin isi acilmaz."""
    from uuid import uuid4

    cl = client
    v = vekil({"geri getir onu": {"is": "Evimi boyatmak istiyorum"}})
    await _new_guest(cl)
    a = (await _yaz(cl, "Evimi boyatmak istiyorum"))["intent_id"]
    b = _is(_ben(a), "sell", "waiting_match", "Bisiklet satmak", yayinda=True)
    n = len(v.gelen)
    r = await _yaz(cl, "Son pencereyi aç", last=a)
    assert r["resume"] == {"intent_id": a, "title": "Evimi boyatmak istiyorum", "go": True} and "Evimi boyatmak" in r["reply"] and not r["intent_id"]
    assert (await _yaz(cl, "Son Sayfayı Aç", last=b))["resume"]["intent_id"] == b
    assert (await _yaz(cl, "az önceki pencereyi geri getir", intent_id=b))["resume"]["intent_id"] == a       # isin icinden: kendisi degil, onceki
    assert (await _yaz(cl, "son pencereyi aç", last=str(uuid4())))["resume"]["intent_id"] == b               # bilinmeyen kimlik: en son isi
    assert len(v.gelen) == n                                                                                  # model beklenmedi
    kayit = str(_q("SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s", b)[0][0])
    assert (await _yaz(cl, "geri getir onu", last=a))["resume"]["intent_id"] == a                             # baska turlu soylerse model gorur
    assert [j["baslik"] for j in v.gelen["geri getir onu"]["acik_isler"] if j.get("son_bakilan")] == ["Evimi boyatmak istiyorum"]
    await _new_guest(cl)
    r = await _yaz(cl, "son pencereyi aç", last=a)                             # baskasinin isi: acilmaz
    assert not r["resume"] and "başka bir pencere yok" in r["reply"]
    assert (await _yaz(cl, "son pencereyi aç", last=kayit))["resume"]["record"]                              # yayindaki kayit herkese aciktir


async def test_bakilan_kaydin_sayfasinda_sohbet(client, vekil):
    """Urun, ilan ya da isletme sayfasinda yazan kisiyi vekil o kayda gore anlar; sayfada olmayan bolum acilmaz, sayfada yazan fiyat soylenir."""
    cl = client
    v = vekil({"bunun fiyatı ne": {"kind": "answer", "reply": "Fiyatı 4.500 TL. Bence 9.999 TL eder."}, "sahibine sormak istiyorum": {"bolum": "message"},
               "satın alayım": {"bolum": "order"}, "bunu yayından kaldır": {"yap": "yayindan_kaldir"}})
    await _new_guest(cl)
    a = (await _yaz(cl, "Evimi boyatmak istiyorum"))["intent_id"]
    b = _is(_ben(a), "sell", "waiting_match", "Bisiklet satmak", yayinda=True)
    kayit = str(_q("SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s", b)[0][0])
    with psycopg.connect(ADMIN, autocommit=True) as d:
        d.execute("""UPDATE core.nodes SET attributes = attributes || '{"fields": [{"label": "Fiyat", "value": "4.500 TL"}]}' WHERE id = %s""", (kayit,))
    # sahibi: kendi kaydinin isi "bu sayfa"dir
    await _yaz(cl, "bunu yayından kaldır", record=kayit)
    x = v.gelen["bunu yayından kaldır"]
    assert x["bulundugu_ekran"]["kendi_kaydi"] and "bolumler" not in x["bulundugu_ekran"]
    assert [j["baslik"] for j in x["acik_isler"] if j.get("bu_sayfa")] == ["Bisiklet satmak"]
    # baskasi: sayfada yazan fiyat soylenir, modelin tahmini soylenmez; is acilmaz
    await _new_guest(cl)
    r = await _yaz(cl, "bunun fiyatı ne", record=kayit)
    assert "4.500 TL" in r["reply"] and "9.999" not in r["reply"] and not r["intent_id"]
    e = v.gelen["bunun fiyatı ne"]["bulundugu_ekran"]
    assert e["kayit"] and e["ad"] == "Bisiklet satmak" and e["bilgiler"]["Fiyat"] == "4.500 TL" and "message" in e["bolumler"] and "kendi_kaydi" not in e
    assert (await _yaz(cl, "sahibine sormak istiyorum", record=kayit))["to"] == "message"
    assert (await _yaz(cl, "satın alayım", record=kayit))["to"] is None        # bu kayit karttan satilmiyor: olmayan bolum acilmaz
    r = await _yaz(cl, "Kapat", record=kayit)
    assert r["leave"] and not r["intent_id"]
    n = _q("SELECT count(*) FROM core.intents WHERE owner_id = (SELECT owner_id FROM core.events WHERE payload ->> 'text' = 'sahibine sormak istiyorum' LIMIT 1)")
    assert n[0][0] == 0
    from uuid import uuid4

    assert (await _yaz(cl, "satın alayım", record=str(uuid4())))["reply"]     # kalkmis kayit: sohbet yine calisir
    assert "bulundugu_ekran" not in v.gelen["satın alayım"]


def test_bakilan_kayitta_sayfadaki_her_bilgi_vekile_gider():
    """Kargo suresi, ucreti, stok, sure, kampanya, yorum: sayfada yazani vekil "yazmıyor" diyemez. Numara ve acik adres gitmez."""
    from app.agent import onrecord

    r = onrecord._facts({
        "title": "Kılıf", "fields": [{"label": "Fiyat", "value": "270 TL"}], "screen": {"head": [], "blocks": []},
        "business": {"offerings": [{"name": "Fön", "price_try": 250, "minutes": 30}], "intro": "Mahallenin salonu", "place": {"city": "Samsun"},
                     "contact": {"phone": "+905551112233", "address": "Gizli Sokak 5"}},
        "order": {"items": [{"name": "Kılıf", "unit": "adet", "available": 100}, {"name": "Cam", "available": 0}], "seller": {"title": "Deneme Ltd."},
                  "delivery": [{"kind": "cargo", "label": "Kargo", "fee_try": 150}, {"kind": "pickup", "label": "Gel al"}],
                  "terms": [{"k": "Kargo", "v": "Ödemeden sonra en geç 3 günde kargoya verilir."}]},
        "promos": [{"title": "Yaz", "text": "yüzde 10", "until": "5 Ocak"}], "reviews": {"avg": 4.5, "count": 2, "items": [{"note": "İyi"}, {"note": None}]}})
    o = r["satin_alma"]
    assert o["kosullar"]["Kargo"].endswith("3 günde kargoya verilir.") and o["teslim"] == ["Kargo: 150 TL", "Gel al"]
    assert o["stok"] == {"Kılıf": "100 adet", "Cam": "tükendi"} and o["satici"] == "Deneme Ltd."
    assert r["sunulanlar"] == ["Fön · 30 dk · 250 TL"] and r["metin"] == "Mahallenin salonu" and r["yer"] == "Samsun"
    assert r["yorumlar"] == {"puan": 4.5, "sayi": 2, "son": ["İyi"]} and "Yaz" in r["kampanyalar"][0]
    tek = onrecord._order({"items": [{"name": "Kılıf", "price_try": 270}], "delivery": [{"label": "Kargo", "fee_try": 150}]})
    assert tek["teslim"] == ["Kargo: 150 TL (1 adet, toplam 420 TL)"]
    assert "0555" not in str(r) and "+90" not in str(r) and "Gizli" not in str(r) and "telefon" in r["iletisim"]
