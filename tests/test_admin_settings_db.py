"""Yonetim › kullanicilar ve ayarlar (069) uctan uca: owner numarayla kisi bulup yonetici yapar; finans yoneticisi
onerir, ikincisi onaylar; oneren onaylayamaz; degisen oneri eski ekrandan onaylanamaz; yetkisiz bolum gelmez."""
import json
import re
import secrets

import psycopg
import pytest

from tests.test_credit_db import client  # noqa: F401  (fikstur)
from tests.test_flow_db import ADMIN
from tests.test_flow_db import client as _client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
KEY = "sponsored_slot_day"


@pytest.fixture
def restore():
    q = "SELECT id, status, attributes FROM core.nodes WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy', 'payment_policy')"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.admin_settings()')").fetchone()[0]:
            pytest.skip("069_admin_settings.sql yuklu degil")
        c.execute("SET ROLE n3_admin")
        prev = c.execute(q).fetchall()
        c.execute("UPDATE core.nodes SET attributes = attributes - 'pending' WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy', 'payment_policy')")
        c.execute("UPDATE core.nodes SET status = 'proposed' WHERE owner_id IS NULL AND kind = 'price' AND name = %s", (KEY,))
    ids: list[str] = []
    yield ids
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        for i, st, a in prev:
            c.execute("UPDATE core.nodes SET status = %s, attributes = %s::jsonb WHERE id = %s", (st, json.dumps(a), i))
        c.execute("UPDATE core.admins SET revoked_at = now() WHERE node_id = ANY(%s::uuid[])", (ids,))


async def _person(cl, name):
    """Telefonu dogrulanmis yeni kisi: (cerez, kimlik, numara)."""
    cl.cookies.clear()
    assert (await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})).status_code == 200
    num = "05" + "".join(str(secrets.randbelow(10)) for _ in range(9))
    assert (await cl.post("/v1/phone/start", json={"phone": num})).status_code == 200
    code = re.search(r"kodunuz: (\d{6})", cl.sms.sent[-1][1]).group(1)
    assert (await cl.post("/v1/phone/verify", json={"code": code})).status_code == 200
    pid = (await cl.get("/v1/admin/whoami")).json()["id"]
    assert (await cl.post("/v1/me/profile", json={"name": name})).status_code == 200     # ad Bilgilerim'den gelir (087)
    return cl.cookies.get("n3_oturum"), pid, num


def _as(cl, who):
    cl.cookies.clear()
    cl.cookies.set("n3_oturum", who[0])


async def _price(cl):
    v = (await cl.get("/v1/admin/settings")).json()
    return next(p for p in v["prices"] if p["key"] == KEY)


async def test_owner_adds_admin_and_two_people_open_a_price(client, restore):  # noqa: F811
    cl = client
    boss, mate, other = await _person(cl, "Sahip Kişi"), await _person(cl, "Finans Kişi"), await _person(cl, "Başka Kişi")
    restore += [boss[1], mate[1], other[1]]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SELECT core.admin_grant(%s, '{owner,finance}')", (boss[1],))

    # yonetici olmayan: ekran ve arama kapali
    _as(cl, other)
    assert (await cl.get("/v1/admin/settings")).status_code == 403
    assert (await cl.post("/v1/admin/people/lookup", json={"query": mate[2]})).status_code == 403
    assert (await cl.post(f"/v1/admin/people/{other[1]}/roles", json={"roles": ["owner"], "reason": "kendim"})).status_code == 403

    # owner: numarayla bulur, ekler; kendine dokunamaz; ad ile arama yok
    _as(cl, boss)
    assert (await cl.post("/v1/admin/people/lookup", json={"query": "Finans Kişi"})).status_code == 422
    r = (await cl.post("/v1/admin/people/lookup", json={"query": mate[2]})).json()["person"]
    assert r["id"] == mate[1] and r["name"] == "Finans Kişi" and r["eligible"] and r["roles"] == []
    r = await cl.post(f"/v1/admin/people/{mate[1]}/roles", json={"roles": ["finance"], "reason": "ikinci onay için"})
    assert r.status_code == 200 and r.json()["status"] == "grant"
    r = await cl.post(f"/v1/admin/people/{boss[1]}/roles", json={"roles": [], "reason": "ayrılıyorum"})
    assert r.status_code == 403 and "Kendi yetkini" in r.json()["detail"]
    v = (await cl.get("/v1/admin/settings")).json()
    assert {a["id"] for a in v["admins"]} >= {boss[1], mate[1]} and v["finance_admins"] >= 2

    # fiyat: owner onerir, kendisi onaylayamaz
    assert (await cl.post(f"/v1/admin/prices/{KEY}/propose", json={"rule": {"kind": "fixed", "amount_kurus": 0}, "reason": "sıfır"})).status_code == 422
    assert (await cl.post("/v1/admin/prices/yok_boyle/propose", json={"rule": {"kind": "fixed", "amount_kurus": 10}, "reason": "olmayan"})).status_code == 404
    assert (await cl.post(f"/v1/admin/prices/{KEY}/propose", json={"rule": {"kind": "fixed", "amount_kurus": 5000}, "reason": "açılış"})).status_code == 200
    first = (await _price(cl))["pending"]
    assert first["mine"] and first["view"]["text"] == "50 TL"
    r = await cl.post(f"/v1/admin/prices/{KEY}/decide", json={"accept": True, "seen": first["seen"]})
    assert r.status_code == 403 and "başka bir yönetici" in r.json()["detail"]

    # ikinci finans yoneticisi: yalniz fiyat bolumu; onerinin degisen halini eski ekrandan onaylayamaz
    _as(cl, mate)
    v = (await cl.get("/v1/admin/settings")).json()
    assert "admins" not in v and v["policy"]
    assert (await cl.get("/v1/admin")).json()["settings_waiting"] == 1
    assert (await cl.get("/v1/me")).json()["admin"]["settings_waiting"] == 1
    _as(cl, boss)
    assert (await cl.post(f"/v1/admin/prices/{KEY}/propose", json={"rule": {"kind": "fixed", "amount_kurus": 7500}, "reason": "düzeltme"})).status_code == 200
    _as(cl, mate)
    r = await cl.post(f"/v1/admin/prices/{KEY}/decide", json={"accept": True, "seen": first["seen"]})
    assert r.status_code == 409 and "değişti" in r.json()["detail"]
    p = await _price(cl)
    assert p["pending"]["by"] == "Sahip Kişi" and not p["pending"]["mine"] and p["now"] is None
    assert (await cl.post(f"/v1/admin/prices/{KEY}/decide", json={"accept": False, "seen": p["pending"]["seen"]})).status_code == 422
    r = await cl.post(f"/v1/admin/prices/{KEY}/decide", json={"accept": True, "seen": p["pending"]["seen"]})
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert (await _price(cl))["now"]["text"] == "75 TL"

    # politika: finans onerir, owner+finance reddeder; degisen satir eski degeriyle gelir
    rules = {f["key"]: v["policy"]["rules"][f["key"]] for f in v["policy"]["fields"]}
    bad = {**rules, "max_topup_kurus": max(v["policy"]["rules"]["packages_kurus"]) - 100}
    r = await cl.post("/v1/admin/credit-policy/propose", json={"rules": bad, "reason": "paketten küçük sınır"})
    assert r.status_code == 422 and "sınırını aşıyor" in r.json()["detail"]
    r = await cl.post("/v1/admin/credit-policy/propose", json={"rules": {**rules, "refund_window_days": 30}, "reason": "iade uzasın"})
    assert r.status_code == 200, r.text
    _as(cl, boss)
    pend = (await cl.get("/v1/admin/settings")).json()["policy"]["pending"]
    assert [x for x in pend["rows"] if x.get("before")] == [{"label": "Karta iade süresi", "value": "30 gün", "before": f"{rules['refund_window_days']} gün"}]
    r = await cl.post("/v1/admin/credit-policy/decide", json={"accept": False, "seen": pend["seen"], "reason": "14 gün yeter"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"

    # kapatma ve denetim izi
    assert (await cl.post(f"/v1/admin/prices/{KEY}/close", json={"reason": "deneme bitti"})).status_code == 200
    assert (await _price(cl))["now"] is None
    log = (await cl.get("/v1/admin")).json()["log"]
    acts = [x["action"] for x in log]
    assert {"admin.lookup", "admin.grant", "price.propose", "price.activate", "price.close", "credit_policy.reject"} <= set(acts)
    assert next(x for x in log if x["action"] == "price.activate")["actor_name"] == "Finans Kişi"
    assert next(x for x in log if x["action"] == "admin.grant" and x["target_label"] == "Finans Kişi")["roles"] == ["Finans"]
    assert mate[2][1:] not in json.dumps(log)

    # cikarilan yonetici ekrani goremez
    assert (await cl.post(f"/v1/admin/people/{mate[1]}/roles", json={"roles": [], "reason": "ayrıldı"})).json()["status"] == "revoke"
    _as(cl, mate)
    assert (await cl.get("/v1/admin/settings")).status_code == 403


async def test_two_people_set_payment_providers(client, restore):  # noqa: F811
    """Odeme kuruluslari (073): oneri, ikinci onay, okuma, tek kisiyle kapatma; gizli deger ekrana gelmez."""
    cl = client
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.payment_settings()')").fetchone()[0]:
            pytest.skip("073_payment_settings.sql yuklu degil")
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = 'proposed', attributes = (attributes - 'rules' - 'pending') || '{"version": 0}'
                      WHERE owner_id IS NULL AND kind = 'payment_policy'""")
    boss, mate = await _person(cl, "Finans Bir"), await _person(cl, "Finans İki")
    restore += [boss[1], mate[1]]
    _as(cl, boss)
    assert (await cl.post("/v1/admin/payments/paytr/check", json={})).status_code == 403
    with psycopg.connect(ADMIN, autocommit=True) as c:
        for p in (boss, mate):
            c.execute("SELECT core.admin_grant(%s, '{finance}')", (p[1],))

    async def pay():
        r = await cl.get("/v1/admin/settings")
        assert r.status_code == 200, r.text
        return r.json()["payments"]

    v = await pay()
    assert not v["active"] and v["pending"] is None and [p["key"] for p in v["providers"]] == ["paytr", "iyzico"]
    assert all(set(k) == {"name", "set"} for p in v["providers"] for k in p["keys"])
    assert (await cl.post("/v1/admin/payments/paytr/check", json={})).json()["ok"] is False     # anahtar yok
    rules = {"primary": "iyzico", "backup": "paytr", "providers": {
        "paytr": {"enabled": True, "test_mode": False, "methods": ["card"]}, "iyzico": {"enabled": True, "test_mode": False, "methods": ["card"]}}}
    r = await cl.post("/v1/admin/payments/propose", json={"rules": {**rules, "backup": "iyzico"}, "reason": "deneme"})
    assert r.status_code == 422 and "aynı olamaz" in r.json()["detail"]
    r = await cl.post("/v1/admin/payments/propose", json={"rules": rules, "reason": "asıl iyzico olsun"})
    assert r.status_code == 200, r.text
    pend = (await pay())["pending"]
    assert pend["mine"] and next(x for x in pend["rows"] if x["label"] == "Asıl kuruluş") == {"label": "Asıl kuruluş", "value": "iyzico", "before": "PayTR"}
    r = await cl.post("/v1/admin/payments/decide", json={"accept": True, "seen": pend["seen"]})
    assert r.status_code == 403
    _as(cl, mate)
    assert (await cl.get("/v1/admin")).json()["settings_waiting"] == 1
    r = await cl.post("/v1/admin/payments/decide", json={"accept": True, "seen": pend["seen"]})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    v = await pay()
    assert v["active"] and v["rules"] == rules and [p["role"] for p in v["providers"]] == ["primary", "backup"]
    r = await cl.post("/v1/admin/payments/iyzico/close", json={"reason": "kuruluşta kesinti"})
    assert r.status_code == 200, r.text
    v = await pay()
    assert not v["rules"]["providers"]["iyzico"]["enabled"] and v["providers"][0]["state"]["level"] == "off"
    assert (await cl.post("/v1/admin/payments/iyzico/close", json={"reason": "yeniden"})).status_code == 404


async def test_two_people_edit_credit_packages(client, restore):  # noqa: F811
    """Kredi paketleri (075): tutar, sira, madde ve acik/kapali; onaydan sonra Fiyatlar ve Kredim ayni sirayla gosterir."""
    from app import legal
    from tests.test_credit_db import BILL, PH
    cl = client
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.payments_bonus_set()')").fetchone()[0]:
            pytest.skip("077_bonus_credit.sql yuklu degil")
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = 'active', attributes = attributes #- '{rules,packages}' WHERE owner_id IS NULL AND kind = 'credit_policy'""")
        c.execute("""UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rules,packages_kurus}', '[10000, 25000]') WHERE owner_id IS NULL AND kind = 'credit_policy'""")
    boss, mate, other = await _person(cl, "Finans Bir"), await _person(cl, "Finans İki"), await _person(cl, "Üye")
    restore += [boss[1], mate[1]]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        for p in (boss, mate):
            c.execute("SELECT core.admin_grant(%s, '{finance}')", (p[1],))
    path = "/v1/admin/credit-packages/propose"
    new = [{"amount_kurus": 75000, "bonus_kurus": 7500, "open": True, "notes": ["Kalabalık ekipler için & hızlı"]}, {"amount_kurus": 10000, "bonus_kurus": 0, "open": False, "notes": []},
           {"amount_kurus": 30000, "bonus_kurus": 0, "open": True, "notes": ["Anında tanımlanır"]}]
    _as(cl, other)
    assert (await cl.post(path, json={"packages": new, "reason": "deneme"})).status_code == 403
    _as(cl, boss)
    v = (await cl.get("/v1/admin/settings")).json()["packages"]
    assert [p["amount_kurus"] for p in v["items"]] == [10000, 25000] and v["items"][0]["notes"] and [p["notes"] for p in v["items"]] == [p["notes"] for p in v["draft"]]
    for bad, why in (([new[1]], "En az bir paket"), ([new[0], new[0]], "farklı olmalı"), ([{**new[0], "amount_kurus": 9_000_000}], "sınırını aşıyor"),
                     ([{**new[0], "bonus_kurus": 75001}], "fazla olamaz")):
        r = await cl.post(path, json={"packages": bad, "reason": "deneme"})
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    for note in ("https://ornek.com", "<b>kalın</b>", " "):
        assert (await cl.post(path, json={"packages": [{**new[0], "notes": [note]}], "reason": "deneme"})).status_code == 422
    r = await cl.post(path, json={"packages": new, "reason": "yeni paketler"})
    assert r.status_code == 200, r.text
    v = (await cl.get("/v1/admin/settings")).json()
    pend = v["policy"]["pending"]
    assert v["packages"]["draft"] == new and pend["title"] == "Kredi paketleri"
    assert [r["label"] for r in pend["rows"]] == ["750\u00a0TL", "100\u00a0TL", "300\u00a0TL", "250\u00a0TL"]
    assert pend["rows"][0]["value"].startswith("Yeni paket: 1. sırada, açık, 75 TL hediye kredi") and pend["rows"][1]["before"].startswith("1. sırada, açık")
    assert pend["rows"][3]["value"] == "Siliniyor"
    _as(cl, mate)
    rules = {f["key"]: v["policy"]["rules"][f["key"]] for f in v["policy"]["fields"]}
    r = await cl.post("/v1/admin/credit-policy/propose", json={"rules": {**rules, "refund_window_days": 30}, "reason": "iade uzasın"})
    assert r.status_code == 409 and "bekleyen önerisi" in r.json()["detail"]
    r = await cl.post("/v1/admin/credit-policy/decide", json={"accept": True, "seen": pend["seen"]})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    _as(cl, other)
    assert [p["amount_kurus"] for p in (await cl.get("/v1/credit")).json()["packages"]] == [75000, 30000]
    assert [p["label"] for p in (await cl.get("/v1/credit")).json()["packages"]] == ["750 TL + 75 TL hediye", "300 TL"]
    # hediye ozette ayri gorunur; odeme gelince ayri parti yazilir, iadede iptal olur
    ask = {"amount_kurus": 75000, "billing": BILL, "phone": PH, "accept_terms": True}
    r = await cl.post("/v1/credit/topup", json=ask)
    assert r.status_code == 200 and r.json()["summary"]["bonus"] == "75 TL" and r.json()["summary"]["total"] == "750 TL", r.text
    with psycopg.connect(ADMIN, autocommit=True) as c:
        oid = "n3t77" + secrets.token_hex(8)
        with c.transaction():
            c.execute("SELECT set_config('app.owner_id', %s, true)", (other[1],))
            c.execute("SELECT core.payment_start('paytr', %s, 75000, %s::jsonb, NULL)", (oid, json.dumps(BILL)))
        assert c.execute("SELECT core.payment_settle(%s, true, 75000, 'ref')", (oid,)).fetchone()[0] == "succeeded"
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 82500 and v["lots"][0]["bonus"] == v["lots"][0]["bonus_remaining"] == "75 TL"
    assert {s["kind_label"]: s["amount"] for s in v["statement"]} == {"Yükleme": "+750 TL", "Hediye kredi": "+75 TL"}
    assert (await cl.post(f"/v1/credit/lots/{v['lots'][0]['id']}/refund")).status_code == 200
    v = (await cl.get("/v1/credit")).json()
    assert v["available_kurus"] == 0 and v["payments"][0]["refunded"] == "750 TL" and v["lots"][0]["bonus_remaining"] is None
    legal._CACHE.update(at=0.0, val=None)
    t = (await cl.get("/fiyatlar")).text
    legal._CACHE.update(at=0.0, val=None)
    assert t.index('data-kurus="75000"') < t.index('data-kurus="30000"') and 'data-kurus="10000"' not in t
    assert "Kalabalık ekipler için &amp; hızlı" in t and f"{rules['refund_window_days']} gün içinde iade" in t


async def test_bank_transfer_order_to_credit(client, restore):  # noqa: F811
    """Dogrudan havale (074): hesap iki kisiyle acilir; siparis kodla bekler; kredi yalniz finans onayiyla yazilir; iade elle."""
    from tests.test_credit_db import BILL, PH
    cl = client
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.admin_transfers()')").fetchone()[0]:
            pytest.skip("074_bank_transfer.sql yuklu degil")
        c.execute("SET ROLE n3_admin")
        c.execute("""UPDATE core.nodes SET status = 'proposed', attributes = (attributes - 'rules' - 'pending') || '{"version": 0}'
                      WHERE owner_id IS NULL AND kind = 'payment_policy'""")
    boss, mate, buyer = await _person(cl, "Finans Bir"), await _person(cl, "Finans İki"), await _person(cl, "Müşteri")
    restore += [boss[1], mate[1]]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        for p in (boss, mate):
            c.execute("SELECT core.admin_grant(%s, '{finance}')", (p[1],))

    async def ok(method, path, body=None):
        r = await cl.request(method, path, json=body)
        assert r.status_code == 200, r.text
        return r.json()
    acc = {"enabled": True, "iban": "TR33 0006 1005 1978 6457 8413 26", "holder": "Deneme A.Ş.", "bank": "Deneme Bankası", "wait_days": 3,
           "qr": "data:image/png;base64,iVBORw0KGgo="}
    rules = {"primary": "paytr", "backup": None, "providers": {"paytr": {"enabled": False, "test_mode": False, "methods": ["card"]}}, "transfer": acc}
    _as(cl, boss)
    r = await cl.post("/v1/admin/payments/propose", json={"rules": {**rules, "transfer": {**acc, "iban": "TR00"}}, "reason": "havale"})
    assert r.status_code == 422 and "IBAN" in r.json()["detail"]
    await ok("POST", "/v1/admin/payments/propose", {"rules": rules, "reason": "havale"})
    _as(cl, mate)
    pend = (await ok("GET", "/v1/admin/settings"))["payments"]["pending"]
    assert pend["rules"]["transfer"]["qr"] == acc["qr"]
    await ok("POST", "/v1/admin/payments/decide", {"accept": True, "seen": pend["seen"]})

    _as(cl, buyer)
    ask = {"amount_kurus": 25000, "billing": BILL, "phone": PH, "accept_terms": True}
    m = next(x for x in (await ok("POST", "/v1/credit/topup", ask))["methods"] if x["id"] == "eft")
    assert m["ready"] and m["direct"]
    x = await ok("POST", "/v1/credit/topup", {**ask, "method": "eft", "payer": "Ali Veli"})
    t, oid = x["transfer"], x["merchant_oid"]
    assert x["checkout"] == {"kind": "transfer"} and re.fullmatch(r"N3[2-9A-HJ-NP-Z]{6}", t["code"])
    assert (t["iban"], t["holder"], t["amount_plain"], t["qr"]) == (acc["iban"], acc["holder"], "250,00", acc["qr"])
    assert (await ok("POST", "/v1/credit/topup", {**ask, "method": "eft", "payer": "Ali Veli"}))["merchant_oid"] == oid   # yinelenmez
    await ok("POST", f"/v1/credit/payments/{oid}/havale", {"sent": True})
    v = await ok("GET", "/v1/credit")
    assert v["available_kurus"] == 0 and v["payments"][0]["status_label"] == "Havale bekleniyor" and v["payments"][0]["transfer"] == oid
    assert (await ok("GET", f"/v1/credit/payments/{oid}"))["transfer"]["sent"]
    _as(cl, boss)                                # baskasinin siparisi: gorulmez, isaretlenmez
    assert (await cl.post(f"/v1/credit/payments/{oid}/havale", json={"sent": True})).status_code == 404

    w = next(x for x in (await ok("GET", "/v1/admin/settings"))["payments"]["transfer"]["waiting"] if x["code"] == t["code"])
    assert w["payer"] == "Ali Veli" and not w["mine"] and w["sent_at"]
    r = await cl.post(f"/v1/admin/transfers/{w['id']}/decide", json={"received": True, "amount_kurus": 24000})
    assert r.status_code == 422 and "aynı değil" in r.json()["detail"]
    await ok("POST", f"/v1/admin/transfers/{w['id']}/decide", {"received": True, "amount_kurus": 25000})
    assert (await cl.post(f"/v1/admin/transfers/{w['id']}/decide", json={"received": True, "amount_kurus": 25000})).status_code == 404
    _as(cl, buyer)
    assert (await cl.post(f"/v1/admin/transfers/{w['id']}/decide", json={"received": True, "amount_kurus": 25000})).status_code == 403
    v = await ok("GET", "/v1/credit")
    assert v["available_kurus"] == 25000 and v["lots"][0]["transfer"] and "transfer" not in await ok("GET", f"/v1/credit/payments/{oid}")
    await ok("POST", f"/v1/credit/lots/{v['lots'][0]['id']}/refund")
    _as(cl, mate)
    ref = next(x for x in (await ok("GET", "/v1/admin/settings"))["payments"]["transfer"]["refunds"] if x["code"] == t["code"])
    await ok("POST", f"/v1/admin/transfers/refunds/{ref['op_id']}", {"sent": True, "reason": "banka işlem 123"})
    await ok("POST", "/v1/admin/payments/transfer/close", {"reason": "hesap değişiyor"})
    _as(cl, buyer)
    p = (await ok("GET", "/v1/credit"))["payments"][0]
    assert p["refunded"] and p["by_transfer"]
