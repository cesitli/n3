"""Satan tarafin akisi uctan uca (072): kalan ayrintilar karti, tek fiyat, yaricapsiz konum, konut turu ve yayindan
once ilan ucreti (fiyat kapaliyken ucretsiz; acikken kredi yetmezse, tutar degismisse ya da onaylanmadiysa yayin yok;
odenen sure icinde yeniden yayin ucretsiz)."""
import json
import re
import secrets

import psycopg
import pytest

from tests.test_credit_db import client  # noqa: F401
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_sponsored_db import _topup

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
FEE = 3000


def _price(status: str, rule: dict | None = None):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = %s, attributes = attributes || jsonb_build_object('version', 1, 'rule', %s::jsonb)
                      WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee'""",
                  (status, json.dumps(rule or {"kind": "fixed", "amount_kurus": FEE})))


async def _sell(cl, price_answer):
    """Evimi satmak: modelin karti -> kalan ayrintilar -> ozet. Donus (is, ozet satirlari)."""
    b = (await cl.post("/v1/chat", json={"message": "Evimi satmak istiyorum"})).json()
    card = b["card"]
    loc = next(c for c in card["components"] if c["type"] == "location")
    assert loc["radius_options"] == []
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "this_week"}, "area": {"value": {"area_id": "İstanbul", "district": "Fatih"}}}})
    d = r.json()["card"]
    ids = {c["id"]: c for c in d["components"]}
    assert ids["cevre"]["type"] == "multi_select" and ids["fiyat"]["type"] == "number" and ids["fiyat"]["later_label"]
    r = await cl.post("/v1/cards/answer", json={"card_id": d["card_id"], "answers": {
        "cevre": {"value": ["okul", "market"]}, "fiyat": price_answer}})
    assert r.status_code == 200, r.text
    conf = r.json()["card"]
    rows = {x["label"]: x["value"] for x in next(c for c in conf["components"] if c["type"] == "confirm")["summary_fields"]}
    r = await cl.post("/v1/cards/answer", json={"card_id": conf["card_id"], "action": "confirm", "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    return b["intent_id"], rows


async def _verify(cl):
    """Bu oturumun telefonunu dogrular (misafir ayni hesapla devam eder)."""
    num = "05" + "".join(str(secrets.randbelow(10)) for _ in range(9))
    assert (await cl.post("/v1/phone/start", json={"phone": num})).status_code == 200
    code = re.search(r"kodunuz: (\d{6})", cl.sms.sent[-1][1]).group(1)
    assert (await cl.post("/v1/phone/verify", json={"code": code})).status_code == 200


async def _vis(cl, iid):
    return (await cl.get(f"/v1/jobs/{iid}/match")).json()["visibility"]


async def test_free_until_price_opens(client):  # noqa: F811
    _price("proposed")
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, rows = await _sell(cl, {"state": "skipped"})
    assert rows["Fiyat"] == "Fiyatı sonra konuşalım" and rows["Çevresindeki kolaylıklar"] == "Okul, Market"
    assert "km" not in " ".join(rows.values()) and "ücretsiz" in rows["İlan ücreti"]
    v = await _vis(cl, iid)
    assert v["fee"]["state"] == "free" and v["preview"]["fields"][0] == {"label": "Fiyat", "value": "Fiyatı sonra konuşalım"}
    plan = (await cl.get(f"/v1/jobs/{iid}")).json()["plan"]
    assert [p["status"] for p in plan] == ["done", "done", "done", "done", "now", "next"]
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    with psycopg.connect(ADMIN) as c:
        t = c.execute("""SELECT i.constraints ->> 'type', n.attributes ->> 'type' FROM core.intents i
                           JOIN core.nodes n ON n.id::text = i.constraints ->> 'listing_id' WHERE i.id = %s""", (iid,)).fetchone()
    assert t == ("konut", "konut")


async def test_fee_paid_before_publish(client):  # noqa: F811
    _price("active", {"kind": "by_key", "field": "type_key", "amounts": {"gayrimenkul": FEE}, "default_kurus": None})
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, rows = await _sell(cl, {"value": 3500000})
    assert rows["Fiyat"] == "3.500.000 TL" and rows["İlan ücreti"].startswith("30 TL")
    v = await _vis(cl, iid)
    assert v["preview"]["fields"][0]["value"] == "3.500.000 TL"
    assert v["fee"]["state"] == "due" and v["fee"]["amount_kurus"] == FEE and not v["fee"]["enough"]
    assert v["fee"]["topup_open"] and v["fee"]["waiting"] is None
    pub = {"on": True, "accept_terms": True}
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json=pub)
    assert r.status_code == 402 and not (await _vis(cl, iid))["on"]          # tutar onaylanmadan yayin yok
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE})
    assert r.status_code == 403 and r.headers["X-N3-Need"] == "phone"        # misafir: once telefon
    await _verify(cl)
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE})
    assert r.status_code == 402 and not (await _vis(cl, iid))["on"]          # kredi yetmiyor
    await _topup(cl, 10000)
    assert (await _vis(cl, iid))["fee"]["enough"]
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE - 1})
    assert r.status_code == 409 and not (await _vis(cl, iid))["on"]          # fiyat degismis
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={**pub, "expected_kurus": FEE})
    assert r.status_code == 200, r.text

    async def left():
        return (await cl.get("/v1/credit")).json()["available_kurus"]
    assert await left() == 10000 - FEE and (await _vis(cl, iid))["fee"] is None
    # Yayindakini guncellemek ve odenen sure icinde yeniden yayinlamak ucretsiz
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True})).status_code == 200
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": False})).status_code == 200
    f = (await _vis(cl, iid))["fee"]
    assert f["state"] == "paid" and f["paid_until"]
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True})).status_code == 200
    assert await left() == 10000 - FEE


async def _pay(cl, iid, amount=FEE, **kw):
    from tests.test_credit_db import BILL, PH
    return await cl.post(f"/v1/jobs/{iid}/pay", json={"amount_kurus": amount, "billing": BILL, "phone": PH, "accept_terms": True,
                                                       "accept_visibility": True, **kw})


async def _callback(cl, oid, kurus=FEE):
    from app.payments.fake import FakeAdapter
    from tests.test_credit_db import SECRET
    r = await cl.post("/v1/payments/callback/fake", data=FakeAdapter(SECRET, "https://test").signed_form(oid, "success", kurus))
    assert r.status_code == 200, r.text


def _q(sql, *a):
    with psycopg.connect(ADMIN) as c:
        return c.execute(sql, a).fetchall()


async def test_pay_only_the_fee(client):  # noqa: F811
    """Kredi yetmiyorsa paket gerekmez (076): yalniz ucret odenir, odeme gelince ilan yayina girer ve fatura isi acilir."""
    if not _q("SELECT to_regprocedure('core.paid_publish(uuid, uuid)')")[0][0]:
        pytest.skip("076_pay_and_publish.sql yuklu degil")
    _price("active")
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, _ = await _sell(cl, {"value": 3500000})
    v = (await cl.get(f"/v1/jobs/{iid}/pay")).json()
    assert v["fee"]["amount_kurus"] == FEE and v["terms_needed"] and not v["on"] and v["billing"] is None
    r = await _pay(cl, iid)
    assert r.status_code == 403 and r.headers["X-N3-Need"] == "phone"
    await _verify(cl)
    # Ozet: sekiller gelir, hicbir sey yazilmaz
    r = await _pay(cl, iid)
    assert r.status_code == 200 and r.json()["summary"]["total"] == "30 TL" and r.json()["summary"]["label"] == "İlan ücreti", r.text
    assert not _q("SELECT 1 FROM core.payments WHERE spend ->> 'ref_id' = %s", iid)
    assert _q("SELECT constraints ? 'on_payment' FROM core.intents WHERE id = %s", iid)[0][0] is False
    assert (await _pay(cl, iid, FEE - 1, method="card")).status_code == 409                       # tutar guncel degil
    assert (await _pay(cl, iid, accept_visibility=False, method="card")).status_code == 412       # sartlar
    r = await _pay(cl, iid, method="card")
    assert r.status_code == 200, r.text
    first = r.json()["merchant_oid"]
    second = (await _pay(cl, iid, method="card")).json()["merchant_oid"]                          # ikinci deneme
    assert not (await _vis(cl, iid))["on"]
    await _callback(cl, first)
    st = (await cl.get(f"/v1/credit/payments/{first}")).json()
    assert st["status"] == "succeeded" and st["published"] and st["intent_id"] == iid
    v = await _vis(cl, iid)
    assert v["on"] and v["preview"]["title"] and v["url"]
    row = _q("""SELECT n.name, n.attributes ->> 'title', n.attributes ->> 'type', n.visibility, i.constraints ? 'on_payment',
                       (n.attributes ->> 'expires_at')::timestamptz BETWEEN now() + interval '13 days' AND now() + interval '15 days'
                  FROM core.intents i JOIN core.nodes n ON n.id::text = i.constraints ->> 'listing_id' WHERE i.id = %s""", iid)[0]
    assert row[0] == row[1] == v["preview"]["title"] and row[2:] == ("konut", "public", False, True)
    assert _q("""SELECT count(*) FROM core.jobs j JOIN core.payments p ON p.id = (j.payload ->> 'payment_id')::uuid
                  WHERE p.merchant_oid = %s AND j.job_type = 'invoice_issue'""", first)[0][0] == 1
    cr = (await cl.get("/v1/credit")).json()
    assert cr["available_kurus"] == 0 and cr["billing"]["city"] == "Samsun" and cr["payments"][0]["label"] == "İlan kayıt ücreti"
    # Ayni bildirim ikinci kez ve ikinci odeme: yeni ilan yok, fazla odenen kredi olarak kalir
    await _callback(cl, first)
    await _callback(cl, second)
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == FEE
    assert not (await cl.get(f"/v1/credit/payments/{second}")).json()["published"]
    assert _q("SELECT count(*) FROM core.nodes WHERE kind = 'listing' AND owner_id = (SELECT owner_id FROM core.intents WHERE id = %s)", iid)[0][0] == 1
    assert (await _pay(cl, iid)).status_code == 409                                               # zaten yayinda
    # Odenen sure icinde kaldirip yeniden yayinlamak ucretsiz
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": False})).status_code == 200
    assert (await _vis(cl, iid))["fee"]["state"] == "paid"


@pytest.mark.parametrize("change", ["price", "closed"])
async def test_paid_but_cannot_publish(client, change):  # noqa: F811
    """Odeme beklerken fiyat degisti ya da is kapandi: ucret dusulmez, ilan yayina girmez, para kredi olarak durur."""
    _price("active")
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, _ = await _sell(cl, {"value": 3500000})
    await _verify(cl)
    oid = (await _pay(cl, iid, method="card")).json()["merchant_oid"]
    if change == "price":
        _price("active", {"kind": "fixed", "amount_kurus": FEE - 1000})
    else:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("UPDATE core.intents SET state = 'cancelled' WHERE id = %s", (iid,))
    await _callback(cl, oid)
    st = (await cl.get(f"/v1/credit/payments/{oid}")).json()
    assert st["status"] == "succeeded" and not st["published"]
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == FEE
    if change == "price":
        f = (await _vis(cl, iid))["fee"]
        assert f["enough"]                          # artik krediyle yayinlanir
        r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "expected_kurus": FEE - 1000})
        assert r.status_code == 200, r.text


async def test_fee_by_bank_transfer(client):  # noqa: F811
    """Ucret havaleyle: siparis iste gorunur; finans yoneticisi onaylayinca ilan yayina girer."""
    from tests.test_admin_settings_db import _as, _person
    acc = {"enabled": True, "iban": "TR330006100519786457841326", "holder": "Deneme A.Ş.", "bank": "Deneme Bankası", "wait_days": 3, "qr": None}
    row = "owner_id IS NULL AND kind = 'payment_policy' AND name = 'default'"
    prev = _q(f"SELECT status, attributes FROM core.nodes WHERE {row}")[0]

    def put(status, attrs):
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET ROLE n3_admin")
            c.execute(f"UPDATE core.nodes SET status = %s, attributes = %s::jsonb WHERE {row}", (status, json.dumps(attrs)))
    _price("active")
    cl = client
    admin = None
    try:
        put("active", {**prev[1], "version": 1, "rules": {"primary": "paytr", "backup": None, "providers": {
            "paytr": {"enabled": False, "test_mode": False, "methods": ["card"]}}, "transfer": acc}})
        admin = await _person(cl, "Finans Bir")
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SELECT core.admin_grant(%s, '{finance}')", (admin[1],))
        seller = await _person(cl, "Satan")
        _as(cl, seller)
        iid, _ = await _sell(cl, {"value": 3500000})
        x = (await _pay(cl, iid, method="eft", payer="Ali Veli")).json()
        assert x["checkout"] == {"kind": "transfer"}
        assert (await _pay(cl, iid, method="eft", payer="Ali Veli")).json()["merchant_oid"] == x["merchant_oid"]
        w = (await _vis(cl, iid))["fee"]["waiting"]
        assert w["merchant_oid"] == x["merchant_oid"] and w["transfer"]["code"] == x["transfer"]["code"]
        job = next(j for j in (await cl.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == iid)
        assert job["status"] == "Havalen bekleniyor. Onaylanınca ilanın yayına girer."
        _as(cl, admin)
        t = next(t for t in (await cl.get("/v1/admin/settings")).json()["payments"]["transfer"]["waiting"] if t["code"] == w["transfer"]["code"])
        r = await cl.post(f"/v1/admin/transfers/{t['id']}/decide", json={"received": True, "amount_kurus": FEE})
        assert r.status_code == 200, r.text
        _as(cl, seller)
        assert (await _vis(cl, iid))["on"] and (await cl.get("/v1/credit")).json()["available_kurus"] == 0
    finally:
        put(*prev)
        if admin:
            with psycopg.connect(ADMIN, autocommit=True) as c:
                c.execute("UPDATE core.admins SET revoked_at = now() WHERE node_id = %s", (admin[1],))


async def test_type_without_a_price_is_published_free(client):  # noqa: F811
    """Ture gore fiyatta listede olmayan tur (default_kurus bos): ucret adimi ucretsizdir, ilan yayina girer."""
    _price("active", {"kind": "by_key", "field": "type_key", "amounts": {"bisiklet": FEE}, "default_kurus": None})
    cl = client
    cl.cookies.clear()
    await _guest(cl)
    iid, rows = await _sell(cl, {"state": "skipped"})
    assert "ücretsiz" in rows["İlan ücreti"] and (await _vis(cl, iid))["fee"]["state"] == "free"
    assert (await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})).status_code == 200
