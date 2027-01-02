"""Randevu ve sipariste islem ucreti (150): yalniz isletme oder, tutari gorup onaylamadan ayrilmaz, is gerceklesince kesilir.
Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
import psycopg
import pytest

from tests.test_attribution_db import _make_due
from tests.test_booking_db import _as, _new_guest
from tests.test_booking_tools_db import _body, _free, _page
from tests.test_flow_db import ADMIN
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_seller_orders_db import _buy, _do, _shop, _state, client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
_LOT: list = []
SABIT = '{"kind": "fixed", "amount_kurus": 500}'


def _q(sql, *a):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else None


def _fiyat(durum="active", kural=SABIT, surum=1):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = %s, attributes = attributes || jsonb_build_object('version', %s::int, 'rule', %s::jsonb)
                      WHERE owner_id IS NULL AND kind = 'price' AND name = 'job_fee'""", (durum, surum, kural))


@pytest.fixture(autouse=True)
def _ucretli():
    _fiyat()
    _LOT.clear()
    yield
    _fiyat("proposed")
    with psycopg.connect(ADMIN, autocommit=True) as c:      # odemesi olmayan deneme kredisi, mutabakat denemelerine karismasin
        c.execute("SET session_replication_role = replica")
        c.execute("DELETE FROM core.credit_ledger WHERE lot_id = ANY (%s)", (_LOT,))


def _sahip(lid):
    return _q("SELECT owner_id FROM core.nodes WHERE id = %s", lid)[0][0]


def _kredi(kim, kurus=None):
    """kurus: yukle; her durumda kullanilabilir kredi doner."""
    if kurus:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET session_replication_role = replica")
            c.execute("UPDATE core.nodes SET attributes = attributes - 'guest' WHERE id = %s", (kim,))
            c.execute("""INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) SELECT %s, 'phone', sha256(convert_to(%s::text, 'UTF8')), now()
                          WHERE NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = %s AND kind = 'phone')""", (kim, str(kim), kim))
            _LOT.append(c.execute("""INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, lot_expires_at)
                         SELECT x, %s, x, x, 'topup', %s, x, now() + interval '1 year' FROM (SELECT uuidv7() AS x) t RETURNING id""", (kim, kurus)).fetchone()[0])
    return _q("SELECT core.credit_available(%s)", kim)[0][0]


def _pay(ref):
    return (_q("SELECT state FROM core.shares WHERE ref_id = %s", ref) or [(None,)])[0][0]


async def _karar(cl, bid, kurus=None, status=200, yol="", **b):
    r = await cl.post(f"/v1/bookings/{bid}/decide{yol}", json={"accept": True, **b}, headers={"X-N3-Share": str(kurus)} if kurus else {})
    assert r.status_code == status, r.text
    return r


async def _iste(cl, lid, sira=0, **more):
    cust = await _new_guest(cl)
    day, t = await _free(cl, lid)
    r = await cl.post(f"/v1/listings/{lid}/book", json=_body(day, t[sira], **more))
    assert r.status_code == 200, r.text
    return cust, r.json()["booking_id"]


async def _soz(cl, kim, bid, cevap):
    await _as(cl, kim)
    rid = _q("SELECT id FROM core.results WHERE ref_id = %s", bid)[0][0]
    r = await cl.post(f"/v1/results/{rid}/attest", json={"answer": cevap})
    assert r.status_code == 200, r.text
    return r.json()["state"]


async def test_isletme_tutari_gorup_onaylar_is_olunca_kesilir(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl)
    o = _sahip(lid)
    cust, bid = await _iste(cl, lid)
    await _as(cl, biz)
    r = await _karar(cl, bid, status=402)
    assert r.headers["x-n3-need"] == "share" and r.json()["share"]["amount"] == "5 TL" and not r.json()["share"]["enough"]
    await _karar(cl, bid, 500, status=402)                                                  # kredisi yok: onayi yetmez
    _kredi(o, 2_000)
    assert (await _karar(cl, bid, status=402)).json()["share"]["enough"]
    await _karar(cl, bid, 499, status=402)                                                  # gordugunden fazlasi alinmaz
    assert _kredi(o) == 2_000 and _q("SELECT status FROM core.bookings WHERE id = %s", bid)[0][0] == "pending"
    _fiyat(kural='{"kind": "fixed", "amount_kurus": 900}', surum=2)                          # istek gelince donar, sonraki fiyat uygulanmaz
    await _karar(cl, bid, 500)
    assert _kredi(o) == 1_500 and _pay(bid) == "held"
    _make_due(bid)
    assert await _soz(cl, biz, bid, "done") == "open" and _pay(bid) == "held"
    assert await _soz(cl, cust, bid, "done") == "confirmed"
    assert _kredi(o) == 1_500 and _pay(bid) == "taken"
    assert not _q("SELECT 1 FROM core.shares s JOIN core.bookings b ON b.id = s.ref_id WHERE b.id = %s AND s.owner_id = b.customer_id", bid)
    await _as(cl, biz)
    haber = (await cl.get("/v1/haberler")).json()["news"]
    assert any("5 TL işlem ücretin kesildi" in n["say"] for n in haber), haber


@pytest.mark.parametrize("son", ["iptal", "gelmedi", "celisti", "ret"])
async def test_is_gerceklesmezse_geri_doner(client, son):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl)
    o = _sahip(lid)
    _kredi(o, 2_000)
    cust, bid = await _iste(cl, lid)
    await _as(cl, biz)
    if son == "ret":
        await _karar(cl, bid, accept=False)                                                 # reddetmek ucretsiz
        assert _pay(bid) is None and _kredi(o) == 2_000
        return
    await _karar(cl, bid, 500)
    if son == "iptal":
        await _as(cl, cust)
        assert (await cl.post(f"/v1/bookings/{bid}/cancel")).status_code == 200
    else:
        _make_due(bid)
        await _soz(cl, biz, bid, "not_done" if son == "gelmedi" else "done")
        await _soz(cl, cust, bid, "not_done")
    assert _pay(bid) == "back" and _kredi(o) == 2_000


async def test_kendiliginden_onay_izinle_surer_izinsiz_bekler(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl, auto=True)
    o = _sahip(lid)
    _kredi(o, 800)

    async def auto():
        return (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["booking"].get("auto")

    assert not await auto()
    _, bid = await _iste(cl, lid)
    await _as(cl, biz)
    b = next(x for x in (await cl.get("/v1/bookings")).json()["requests"] if x["id"] == bid)
    assert b["status"] == "pending" and b["auto_waits"] and _pay(bid) is None
    r = await cl.post("/v1/credit/mandates", json={"price_key": "job_fee", "version": 1, "monthly_budget_kurus": 10_000})
    assert r.status_code == 200, r.text
    assert await auto()
    _, iki = await _iste(cl, lid, 3)
    assert _q("SELECT status FROM core.bookings WHERE id = %s", iki)[0][0] == "confirmed" and _pay(iki) == "held" and _kredi(o) == 300
    _, uc = await _iste(cl, lid, 6)                                                         # kredi yetmedi: musterinin istegi dusmez, isletmeyi bekler
    assert _q("SELECT status FROM core.bookings WHERE id = %s", uc)[0][0] == "pending" and _kredi(o) == 300


async def test_duzenli_randevuda_toplam_bir_kez_sorulur(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl, repeat_max=8)
    o = _sahip(lid)
    _kredi(o, 5_000)
    _, bid = await _iste(cl, lid, 2, repeat={"every": 7, "count": 2})
    n = _q("SELECT count(*) FROM core.bookings WHERE series = (SELECT series FROM core.bookings WHERE id = %s)", bid)[0][0]
    await _as(cl, biz)
    s = (await _karar(cl, bid, status=402, yol="?series=true")).json()["share"]
    assert n == 2 and s["kurus"] == 1_000
    await _karar(cl, bid, 1_000, yol="?series=true")
    assert _kredi(o) == 4_000


async def test_ekip_uyesi_isletmenin_kredisini_izinsiz_harcamaz(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl)
    o = _sahip(lid)
    _kredi(o, 2_000)
    _, bid = await _iste(cl, lid)
    uye = await _new_guest(cl)
    ben = (await cl.get("/v1/me")).json()
    kim = _q("SELECT id FROM core.nodes WHERE kind = 'person' ORDER BY created_at DESC LIMIT 1")[0][0]
    mid = _q("""INSERT INTO core.members (owner_id, listing_id, member_id, label, role, perms, status, invite_expires, accepted_at)
                VALUES (%s, %s, %s, 'Can', 'manager', '{booking.read,booking.write}', 'active', now(), now()) RETURNING id""", o, lid, kim)[0][0]
    assert ben and uye
    yol = f"/v1/memberships/{mid}/bookings/{bid}/decide"
    r = await cl.post(yol, json={"accept": True}, headers={"X-N3-Share": "500"})
    assert r.status_code == 409 and "x-n3-need" not in r.headers and "İşletme sahibi" in r.json()["detail"], r.text
    await _as(cl, biz)
    assert (await cl.post("/v1/credit/mandates", json={"price_key": "job_fee", "version": 1, "monthly_budget_kurus": 10_000})).status_code == 200
    await _as(cl, uye)
    r = await cl.post(yol, json={"accept": True})
    assert r.status_code == 200 and _pay(bid) == "held" and _kredi(o) == 1_500, r.text


async def test_odenen_siparis_durmaz_ucret_kargoda_sorulur_iadede_doner(client):  # noqa: F811
    cl = client
    biz, _, lid, o = await _shop(cl)
    cust = await _new_guest(cl)
    oid = await _buy(cl, lid)
    assert _state(oid) == ("accepted", "paid") and _pay(oid) is None                        # alicinin odemesi ucret yuzunden takilmaz
    _kredi(o, 2_000)
    await _as(cl, biz)
    await _do(cl, oid, "shipped", 402, carrier="Yurtiçi Kargo", tracking="1234567")
    r = await cl.post(f"/v1/orders/{oid}", json={"action": "shipped", "carrier": "Yurtiçi Kargo", "tracking": "1234567"}, headers={"X-N3-Share": "500"})
    assert r.status_code == 200 and _pay(oid) == "held", r.text
    await _do(cl, oid, "shipped", carrier="Yurtiçi Kargo", tracking="7654321")               # duzeltme bir daha almaz
    assert await _soz(cl, cust, oid, "done") == "confirmed"
    assert _pay(oid) == "taken" and _kredi(o) == 1_500
    await _do(cl, oid, "withdraw", note="Küçük geldi")
    await _as(cl, biz)
    await _do(cl, oid, "return_done")
    assert _pay(oid) == "back" and _kredi(o) == 2_000


async def test_kapaliyken_ve_kisitli_meslekte_ucret_yok(client):  # noqa: F811
    cl = client
    biz, _, lid = await _page(cl)
    _q("UPDATE core.nodes SET attributes = attributes || '{\"type\": \"avukat\"}' WHERE id = %s", lid)
    _, bid = await _iste(cl, lid)
    _fiyat("proposed")
    _q("UPDATE core.nodes SET attributes = attributes || '{\"type\": \"kuafor\"}' WHERE id = %s", lid)
    _, iki = await _iste(cl, lid, 3)
    _fiyat()                                                                                # sonradan acilan ucret eski istege uygulanmaz
    await _as(cl, biz)
    for x in (bid, iki):
        await _karar(cl, x)
        assert _pay(x) is None
