"""Abonelik ve paket. Veritabani kurali: db/tests/025_packages_test.sql; uctan uca: N3_TEST_ADMIN_URL ile."""
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import modules, packages, workspace
from app.agent.flow import FlowError
from app.assistant import actions as A
from app.cashbook import today
from app.screens.compose import panel_screen
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)


def test_plan_and_sell_in():
    p = packages.PlanIn(name="  10 seans   pilates ", uses=10, days=60, price="2.500")
    assert p.name == "10 seans pilates" and p.kurus() == 250000
    assert packages.PlanIn(name="Aylık", days=30).kurus() is None
    for bad in ({"name": "x"}, {"name": "", "uses": 1}, {"name": "x", "uses": 0}, {"name": "x", "days": 2000},
                {"name": "x", "uses": 1, "price": "-5"}, {"name": "x", "uses": 1, "foo": 1}):
        with pytest.raises(ValidationError):
            packages.PlanIn(**bad)
    s = packages.SellIn(plan_id=uuid4(), customer_name=" Ayşe ", customer_phone="0555 111 22 33")
    assert s.customer_name == "Ayşe" and s.customer_phone == "+905551112233" and s.starts_on is None
    with pytest.raises(ValidationError):
        packages.SellIn(plan_id=uuid4(), starts_on=today() + timedelta(days=90))


def test_describe_and_match():
    assert packages.describe(10, 30) == "10 kullanım · 30 gün"
    assert packages.describe(None, 30) == "Sınırsız kullanım · 30 gün" and packages.describe(5, None) == "5 kullanım · süresiz"
    items = [{"id": "1", "customer_name": "Ayşe Yılmaz", "state": "active"}, {"id": "2", "customer_name": "Ayşe Kaya", "state": "active"},
             {"id": "3", "customer_name": "Can", "state": "active"}, {"id": "4", "customer_name": "Deniz", "state": "expired"}]
    assert packages.match(items, "can")["id"] == "3" and packages.match(items, "ayse kaya")["id"] == "2"
    assert packages.match(items, "ayşe") is None and packages.match(items, "deniz") is None and packages.match(items, "") is None
    assert packages.ends_text(None) == "süresiz" and packages.ends_text(today().isoformat()) == "bugün bitiyor"


def test_module_perms_and_presets():
    m = modules.get("package")
    assert m and m.kind == "business" and "025_packages.sql" in m.migrations
    assert {"package.read", "package.write"} <= set(workspace.preset("staff"))
    assert "package.read" in workspace.preset("accountant") and "package.write" not in workspace.preset("accountant")
    acts = {a.name: a for a in modules.actions_for({"quote"})}
    assert "package.list" in acts and acts["package.use"].write


def test_panel():
    s = panel_screen({"packages": {"active": 3, "renew_soon": 1, "plans": 2, "low": 1}, "roles": []})
    ids = [b["id"] for b in s["blocks"]]
    assert "packages" in ids and "a_packages" in ids
    s = panel_screen({"packages": {"active": 3, "renew_soon": 0, "plans": 2, "low": 0}, "roles": []})
    assert "a_packages" not in [b["id"] for b in s["blocks"]]


async def test_assistant_use_check(monkeypatch):
    items = [{"id": str(uuid4()), "customer_name": "Ayşe", "name": "10 seans", "state": "active", "remaining": 4},
             {"id": str(uuid4()), "customer_name": "Can", "name": "Aylık", "state": "active", "remaining": None}]

    async def fake_board(conn, owner_id, pages):
        return pages[0], {"items": items}

    monkeypatch.setattr(A, "_pkg_board", fake_board)
    page = A.Page(intent_id=uuid4(), listing_id=uuid4(), name="Stüdyo", caps=["quote"], items=[], cfg={})
    label, args = await A._check_package_use(None, uuid4(), [page], {"customer": "ayşe", "note": "pazartesi"})
    assert args == {"package_id": items[0]["id"], "note": "pazartesi"} and "kalan 3 hak" in label
    label, _ = await A._check_package_use(None, uuid4(), [page], {"customer": "Can"})
    assert "kalan" not in label
    with pytest.raises(FlowError):
        await A._check_package_use(None, uuid4(), [page], {"customer": "Zeynep"})


# ---------------------------------------------------------------------------
# Uctan uca (025 yuklu test veritabani)
# ---------------------------------------------------------------------------
SETUP = {
    "contact": {"phone": "0362 123 45 67"},
    "business_name": "Pilates Stüdyo", "business_type": "kuafor",
    "services": [{"name": "Seans", "minutes": 60, "price_try": 400}],
    "days": [1, 2, 3, 4, 5, 6, 7], "open": "08:00", "close": "20:00", "step": 60, "capacity": 1,
    "horizon_days": 14, "min_notice": 0, "place": {"city": "Sinop", "district": "Gerze"},
}


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_package_end_to_end(client):  # noqa: F811
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regclass('core.packages')").fetchone()[0]:
            pytest.skip("025_packages.sql yuklu degil")
    cl = client
    await _guest(cl)
    owner_cookie = cl.cookies.get("n3_oturum")
    assert (await cl.get("/v1/packages")).json() == {"pages": [], "board": None}
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text

    r = await cl.post("/v1/packages/plans", json={"name": "2 seans", "uses": 2, "days": 30, "price": "800"})
    assert r.status_code == 200, r.text
    plan = r.json()["id"]
    assert (await cl.post("/v1/packages/plans", json={"name": "x"})).status_code == 422
    r = await cl.post("/v1/packages", json={"plan_id": plan, "customer_name": "Ayşe", "customer_phone": "05551112233"})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    b = (await cl.get("/v1/packages")).json()["board"]
    assert b["plans"][0]["text"] == "2 kullanım · 30 gün" and b["active"] == 1
    i = b["items"][0]
    assert i["remaining"] == 2 and i["state"] == "active" and i["price"] == "800 TL" and i["renewable"]

    # satis deftere aday (tutar tanimdan)
    cand = next(c for c in (await cl.get("/v1/cashbook")).json()["book"]["pending"] if c["source"] == "package")
    assert cand["amount_kurus"] == 80000

    # kullanim: yanlis olani geri alinir; hak bitince kullanilamaz
    u1 = (await cl.post(f"/v1/packages/{pid}/use", json={"note": "Salı"})).json()
    assert u1["remaining"] == 1
    assert (await cl.post(f"/v1/packages/uses/{u1['use_id']}/undo")).json()["remaining"] == 2
    assert (await cl.post(f"/v1/packages/uses/{u1['use_id']}/undo")).status_code == 409
    for left in (1, 0):
        assert (await cl.post(f"/v1/packages/{pid}/use", json={})).json()["remaining"] == left
    r = await cl.post(f"/v1/packages/{pid}/use", json={})
    assert r.status_code == 409 and "hakkı bitti" in r.json()["detail"]
    hist = (await cl.get(f"/v1/packages/{pid}/uses")).json()["uses"]
    assert [h["kind"] for h in hist].count("undo") == 1 and len(hist) == 4

    # musteri baglantisi: oturumsuz, telefon gorunmez
    lk = (await cl.post(f"/v1/packages/{pid}/link")).json()
    assert lk["wa"].startswith("https://wa.me/905551112233?text=")
    token = lk["url"].rsplit("/", 1)[1]
    cl.cookies.clear()
    v = (await cl.get(f"/v1/pk/{token}")).json()
    assert v["business"] == "Pilates Stüdyo" and v["remaining"] == 0 and v["state"] == "used_up"
    assert len(v["used_on"]) == 2 and "customer_phone" not in v
    assert (await cl.get("/v1/pk/" + "x" * 30)).status_code == 404

    # yenileme (abonelik): bir kez; yeni satis da deftere aday
    cl.cookies.set("n3_oturum", owner_cookie)
    r = await cl.post(f"/v1/packages/{pid}/renew")
    assert r.status_code == 200, r.text
    nid = r.json()["id"]
    assert (await cl.post(f"/v1/packages/{pid}/renew")).status_code == 409
    items = {i["id"]: i for i in (await cl.get("/v1/packages")).json()["board"]["items"]}
    assert items[pid]["renewed"] and items[nid]["remaining"] == 2
    pend = [c for c in (await cl.get("/v1/cashbook")).json()["book"]["pending"] if c["source"] == "package"]
    assert len(pend) == 2
    # iptal adayi dusurur
    assert (await cl.post(f"/v1/packages/{nid}/cancel")).status_code == 200
    pend = [c for c in (await cl.get("/v1/cashbook")).json()["book"]["pending"] if c["source"] == "package"]
    assert len(pend) == 1
    assert (await cl.post(f"/v1/packages/{nid}/use", json={})).status_code == 409

    # yabanci
    await _guest(cl)
    assert (await cl.post(f"/v1/packages/{pid}/use", json={})).status_code == 404
    assert (await cl.get(f"/v1/packages/{pid}/uses")).status_code == 404
