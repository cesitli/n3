"""Paketin icerigi ve satis kosullari (091) uctan uca: finans onerir, baskasi onaylar; uye haklariyla ilan yayinlar ve
one cikarir, kredisi dusmez; iadede kullandiginin bedeli duser. Cekirdek kurallari: db/tests/091_package_contents_test.sql."""
import json
import secrets
from datetime import date, timedelta

import psycopg
import pytest

from tests.test_admin_settings_db import _as, _person, restore  # noqa: F401
from tests.test_credit_db import BILL, PH, client  # noqa: F401
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_listing_fee_db import _price, _q, _sell, _verify, _vis

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
PATH = "/v1/admin/credit-packages/propose"
RICH = {"amount_kurus": 50000, "open": True, "notes": ["Anında tanımlanır"], "name": "Usta", "intro": "Ekipler için", "badge": "Kampanya",
        "highlight": True, "limit": 1, "stock": 50, "rights": [{"price_key": "listing_fee", "count": 2}], "rights_days": 90}
HIDDEN = {"amount_kurus": 20000, "open": True, "notes": [], "name": "Sana özel", "hidden": True}
ORG = {"amount_kurus": 30000, "open": True, "notes": [], "for": ["org"]}


@pytest.fixture(autouse=True)
def ready(restore):  # noqa: F811
    if not _q("SELECT to_regclass('core.fee_grants')")[0][0]:
        pytest.skip("091_package_contents.sql yuklu degil")
    from app import legal
    legal._CACHE.update(at=0.0, val=None)
    yield restore
    legal._CACHE.update(at=0.0, val=None)


def _packages(packs):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = 'active', attributes = jsonb_set(jsonb_set(attributes - 'pending', '{rules,packages}', %s::jsonb),
                       '{rules,packages_kurus}', %s::jsonb) WHERE owner_id IS NULL AND kind = 'credit_policy'""",
                  (json.dumps(packs), json.dumps([p["amount_kurus"] for p in packs])))


def _pay(owner, kurus):
    oid = "n3t91" + secrets.token_hex(8)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        with c.transaction():
            c.execute("SELECT set_config('app.owner_id', %s, true)", (str(owner),))
            c.execute("SELECT core.payment_start('paytr', %s, %s, %s::jsonb, NULL)", (oid, kurus, json.dumps(BILL)))
        assert c.execute("SELECT core.payment_settle(%s, true, %s, 'ref')", (oid, kurus)).fetchone()[0] == "succeeded"


async def test_two_people_build_a_rich_package(client, ready):  # noqa: F811
    cl = client
    a, b = await _person(cl, "Finans Bir"), await _person(cl, "Finans İki")
    ready += [a[1], b[1]]
    for x in (a, b):
        _q("SELECT core.admin_grant(%s, '{finance}')::text", x[1])
    _packages([{"amount_kurus": 10000, "open": True, "notes": []}])
    _as(cl, a)
    v = (await cl.get("/v1/admin/settings")).json()["packages"]
    assert v["rich"] and {r["key"] for r in v["rights"]} >= {"listing_fee", "page_publish", "booking_form", "sponsored_slot_day"}
    assert v["templates"] and not any("amount_kurus" in t for t in v["templates"])       # fiyati yonetici yazar
    # hazir baslangiclarin hepsi, tutar yazilinca gecerli bir pakettir
    ready_made = [{"amount_kurus": 10000 * (i + 1), "open": True, "notes": [], **{k: x for k, x in t.items() if k not in ("label", "days")}}
                  for i, t in enumerate(v["templates"])]
    r = await cl.post(PATH, json={"packages": ready_made, "reason": "hazir paketler"})
    assert r.status_code == 200, r.text
    day = date.today()
    for bad, why in (({"rights": [{"price_key": "match_fee", "count": 1}]}, "geçersiz ya da iki kez"), ({"rights": None}, "hak yok"),
                     ({"from": str(day), "until": str(day - timedelta(days=1))}, "başlangıçtan önce")):
        r = await cl.post(PATH, json={"packages": [{**RICH, **bad}], "reason": "deneme"})
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    r = await cl.post(PATH, json={"packages": [RICH, {**HIDDEN, "highlight": True}], "reason": "deneme"})
    assert r.status_code == 422 and "Yalnız bir paket" in r.json()["detail"]
    for bad in ({"badge": "<b>x</b>"}, {"limit": 0}, {"stock": "5"}, {"for": ["herkes"]}, {"from": "dün"}, {"baska": 1}):
        assert (await cl.post(PATH, json={"packages": [{**RICH, **bad}], "reason": "deneme"})).status_code == 422, bad
    rich = {**RICH, "from": str(day), "until": str(day + timedelta(days=10))}
    r = await cl.post(PATH, json={"packages": [rich, HIDDEN, ORG], "reason": "yeni paketler"})
    assert r.status_code == 200, r.text
    _as(cl, b)
    pend = (await cl.get("/v1/admin/settings")).json()["policy"]["pending"]
    row = pend["rows"][0]["value"]       # onaylayan her alani gorur
    for x in ("ad: Usta", "tanıtım: Ekipler için", "etiket: Kampanya", "2 ilan yayını (90 gün geçerli)", "öne çıkarılır", "satış başlangıcı",
              "satışın son günü", "hesap başına en çok 1 kez", "toplam 50 adet"):
        assert x in row, (x, row)
    assert "yalnız bağlantıyla" in pend["rows"][1]["value"] and "kurum hesapları" in pend["rows"][2]["value"]
    r = await cl.post("/v1/admin/credit-policy/decide", json={"accept": True, "seen": pend["seen"]})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    v = (await cl.get("/v1/admin/settings")).json()["packages"]
    assert v["items"][0]["stats"] and "2 ilan yayını" in v["items"][0]["about"]
    t = (await cl.get("/fiyatlar")).text
    assert "<h2>Usta</h2>" in t and "2 ilan yayını" in t and " adet kaldı<" in t and "Sana özel" not in t


async def test_member_uses_package_rights(client):  # noqa: F811
    _price("active", {"kind": "fixed", "amount_kurus": 3000})
    _packages([RICH, HIDDEN, ORG])
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, _ = await _sell(cl, {"state": "skipped"})
    await _verify(cl)
    me = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
    v = (await cl.get("/v1/credit")).json()
    assert [p["amount_kurus"] for p in v["packages"]] == [50000, 30000] and v["rights"] == []
    assert v["packages"][0]["rights"] == ["2 ilan yayını"] and v["packages"][0]["block"] is None
    assert "hesap türü" in v["packages"][1]["block"]
    v = (await cl.get("/v1/credit?paket=20000")).json()
    assert [p["amount_kurus"] for p in v["packages"]] == [50000, 20000, 30000]
    ask = {"billing": BILL, "phone": PH, "accept_terms": True}
    s = (await cl.post("/v1/credit/topup", json={**ask, "amount_kurus": 50000})).json()["summary"]
    assert s["package"] == "Usta" and s["rights"] == ["2 ilan yayını"] and "90 gün" in s["rights_note"]
    r = await cl.post("/v1/credit/topup", json={**ask, "amount_kurus": 30000})
    assert r.status_code == 409 and "hesap türü" in r.json()["detail"]

    assert (await _vis(cl, iid))["fee"]["state"] == "due"
    _pay(me, 50000)
    r = await cl.post("/v1/credit/topup", json={**ask, "amount_kurus": 50000})
    assert r.status_code == 409 and "sayıya ulaştın" in r.json()["detail"]
    f = (await _vis(cl, iid))["fee"]
    assert f["state"] == "free" and f["free_left"] == 2 and "Paketindeki haktan" in f["note"]
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    # kaldirip yeniden yayinlamak ikinci hak harcamaz
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": False})).status_code == 200
    assert (await _vis(cl, iid))["fee"]["state"] == "paid"
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True})).status_code == 200
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 50000 and v["rights"][0]["text"] == "1 ilan yayını" and v["rights"][0]["package"] == "Usta"
    # iade: kullanilan hakkin bedeli duser, kalan hak iptal olur
    lot = v["lots"][0]
    assert lot["rights_used"] == "30 TL" and lot["refund"] == "470 TL" and lot["refundable"]
    assert (await cl.post(f"/v1/credit/lots/{lot['id']}/refund")).status_code == 200
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 0 and v["rights"] == [] and v["payments"][0]["refunded"] == "470 TL"


async def test_right_has_a_price_limit(client, ready):  # noqa: F811
    """092: fiyati ture gore degisen kalemde hak sinirsiz verilmez; sinirin ustundeki ilanda ucret istenir."""
    if not _q("SELECT to_regprocedure('core.fee_rights_list()') IS NOT NULL")[0][0]:
        pytest.skip("092_right_limits.sql yuklu degil")
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, _ = await _sell(cl, {"state": "skipped"})
    await _verify(cl)
    member = cl.cookies.get("n3_oturum")
    me = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
    rule = {"kind": "by_key", "field": "type_key", "amounts": {"gayrimenkul": 10000}, "default_kurus": 1000}      # ev ilani: ust turunun tutari
    _price("active", rule)
    boss = await _person(cl, "Finans Bir")
    ready.append(boss[1])
    _q("SELECT core.admin_grant(%s, '{finance}')::text", boss[1])
    _packages([{k: v for k, v in RICH.items() if k != "stock"}])
    _as(cl, boss)
    v = (await cl.get("/v1/admin/settings")).json()["packages"]
    opt = next(r for r in v["rights"] if r["key"] == "listing_fee")
    assert opt["varies"] and (opt["min_kurus"], opt["max_kurus"]) == (1000, 10000) and [t["kurus"] for t in opt["types"]] == [10000, 1000]
    assert "fiyat sınırı yok" in v["items"][0]["warn"]
    r = await cl.post(PATH, json={"packages": [RICH], "reason": "deneme"})
    assert r.status_code == 422 and "fiyat sınırı yaz" in r.json()["detail"], r.text
    r = await cl.post(PATH, json={"packages": [{**RICH, "rights": [{"price_key": "listing_fee", "count": 2, "max_kurus": 500}]}], "reason": "deneme"})
    assert r.status_code == 422 and "hiçbir türü kapsamıyor" in r.json()["detail"], r.text
    two = [{"price_key": "listing_fee", "count": 5, "max_kurus": 2500}, {"price_key": "listing_fee", "count": 1, "max_kurus": 10000}]
    r = await cl.post(PATH, json={"packages": [{**RICH, "rights": two}], "reason": "iki sınır"})
    assert r.status_code == 200, r.text

    cl.cookies.clear()
    cl.cookies.set("n3_oturum", member)
    _packages([{**RICH, "rights": two[:1]}])
    _pay(me, 50000)
    f = (await _vis(cl, iid))["fee"]
    assert f["state"] == "due" and f["amount_kurus"] == 10000 and "25 TL'ye kadar" in f["limit_note"] and "100 TL" in f["limit_note"]
    rights = (await cl.get("/v1/credit")).json()["rights"]
    assert rights[0]["text"] == "5 ilan yayını (ücreti 25 TL'ye kadar olanlar)"
    _price("active", {**rule, "amounts": {"gayrimenkul": 2000}})
    assert (await _vis(cl, iid))["fee"]["free_left"] == 5
