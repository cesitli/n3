"""Is emri. Veritabani kurali: db/tests/024_work_orders_test.sql; uctan uca: N3_TEST_ADMIN_URL ile."""
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import modules, workorders, workspace
from app.agent.flow import FlowError
from app.assistant import actions as A
from app.cashbook import today
from app.screens.compose import panel_screen
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)


def test_order_in_and_total():
    o = workorders.OrderIn(title="  Kombi   bakımı ", customer_phone="0555 111 22 33",
                           lines=[{"name": "İşçilik", "unit_price": "1.500"}, {"name": "Conta", "qty": "2", "unit_price": "125,50"},
                                  {"name": "Kontrol", "qty": "0.5"}])
    assert o.title == "Kombi bakımı" and o.customer_phone == "+905551112233"
    assert o.total_kurus() == 175100
    assert [ln.db() for ln in o.lines] == [{"name": "İşçilik", "qty": 1, "unit_kurus": 150000},
                                           {"name": "Conta", "qty": 2, "unit_kurus": 12550},
                                           {"name": "Kontrol", "qty": 0.5, "unit_kurus": 0}]
    for bad in ({"title": ""}, {"title": "x", "lines": [{"name": "a", "qty": 0}]},
                {"title": "x", "lines": [{"name": "a", "qty": "1.234"}]}, {"title": "x", "lines": [{"name": "a", "unit_price": "-5"}]},
                {"title": "x", "customer_phone": "123"}, {"title": "https://kotu.example"},
                {"title": "x", "due_on": (today() + timedelta(days=400)).isoformat()}, {"title": "x", "price": 5}):
        with pytest.raises(ValidationError):
            workorders.OrderIn(**bad)


def test_rounding_matches_db():
    assert workorders._mul(Decimal("0.5"), 3) == 2 and workorders._mul(Decimal("1.5"), 1) == 2   # yarim yukari
    assert workorders._mul(2, 12550) == 25100


def test_status_flow_is_the_db_rule():
    assert workorders.NEXT["open"] == ("in_progress", "waiting", "done", "cancelled")
    assert "delivered" not in workorders.NEXT["in_progress"] and workorders.NEXT["done"] == ("delivered", "in_progress")
    assert workorders.NEXT["delivered"] == () and workorders.NEXT["cancelled"] == ()
    assert set(workorders.ACTION) == {s for v in workorders.NEXT.values() for s in v}


def test_share_text_and_match():
    t = workorders.share_text("Usta Servis", 3, "Kombi", "https://x/ie/abc")
    assert "iş #3 (Kombi)" in t and t.endswith("https://x/ie/abc")
    items = [{"no": 1, "title": "Kombi bakımı", "customer_name": "Ayşe"}, {"no": 2, "title": "Petek", "customer_name": None},
             {"no": 3, "title": "Kombi değişimi", "customer_name": "Can"}]
    assert workorders.match(items, "#2")["no"] == 2 and workorders.match(items, "3")["no"] == 3
    assert workorders.match(items, "ayşe")["no"] == 1 and workorders.match(items, "kombi") is None
    assert workorders.match(items, "9") is None and workorders.match(items, "") is None


def test_module_perms_and_presets():
    m = modules.get("workorder")
    assert m and m.kind == "business" and "024_work_orders.sql" in m.migrations
    assert {"workorder.read", "workorder.write"} <= {p["id"] for p in modules.perms()}
    assert {"workorder.read", "workorder.write"} <= set(workspace.preset("staff"))
    assert "workorder.read" in workspace.preset("accountant") and "workorder.write" not in workspace.preset("accountant")
    acts = {a.name: a for a in modules.actions_for({"quote"})}
    assert "workorder.list" in acts and acts["workorder.status"].write


def test_panel():
    s = panel_screen({"workorders": {"open": 4, "due_today": 1, "overdue": 2, "done": 1}, "roles": []})
    ids = [b["id"] for b in s["blocks"]]
    assert "workorders" in ids and "a_workorders" in ids
    s = panel_screen({"workorders": {"open": 4, "due_today": 0, "overdue": 0, "done": 0}, "roles": []})
    assert "a_workorders" not in [b["id"] for b in s["blocks"]]


async def test_assistant_status_check(monkeypatch):
    items = [{"id": str(uuid4()), "no": 3, "title": "Kombi", "customer_name": None, "status": "done", "status_label": "Bitti",
              "total_kurus": 100000}]

    async def fake_board(conn, owner_id, pages):
        return pages[0], {"items": items}

    monkeypatch.setattr(A, "_wo_board", fake_board)
    page = A.Page(intent_id=uuid4(), listing_id=uuid4(), name="Usta", caps=["quote"], items=[], cfg={})
    label, args = await A._check_workorder_status(None, uuid4(), [page], {"order": "#3", "status": "delivered"})
    assert args == {"order_id": items[0]["id"], "status": "delivered"} and "deftere aday" in label
    for bad in ({"order": "9", "status": "delivered"}, {"order": "3", "status": "waiting"}, {"order": "3", "status": "x"}):
        with pytest.raises(FlowError):
            await A._check_workorder_status(None, uuid4(), [page], bad)


# ---------------------------------------------------------------------------
# Uctan uca (024 yuklu test veritabani)
# ---------------------------------------------------------------------------
SETUP = {
    "contact": {"phone": "0362 123 45 67"},
    "business_name": "Usta Servis", "business_type": "kuafor",
    "services": [{"name": "Bakım", "minutes": 60, "price_try": 1500}],
    "days": [1, 2, 3, 4, 5, 6, 7], "open": "08:00", "close": "20:00", "step": 60, "capacity": 1,
    "horizon_days": 14, "min_notice": 0, "place": {"city": "Sinop", "district": "Ayancık"},
}


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_work_order_end_to_end(client):  # noqa: F811
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regclass('core.work_orders')").fetchone()[0]:
            pytest.skip("024_work_orders.sql yuklu degil")
    cl = client
    await _guest(cl)
    owner_cookie = cl.cookies.get("n3_oturum")
    assert (await cl.get("/v1/workorders")).json() == {"pages": [], "board": None}
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text

    r = await cl.post("/v1/workorders", json={"title": "Kombi bakımı", "customer_name": "Ayşe", "customer_phone": "05551112233",
                                              "lines": [{"name": "İşçilik", "unit_price": "1.500"},
                                                        {"name": "Conta", "qty": 2, "unit_price": "125,50"}],
                                              "due_on": today().isoformat()})
    assert r.status_code == 200, r.text
    wid, no = r.json()["id"], r.json()["no"]
    assert no == 1 and r.json()["total"] == "1.751 TL"
    b = (await cl.get("/v1/workorders")).json()["board"]
    assert b["items"][0]["status"] == "open" and b["items"][0]["total"] == "1.751 TL"
    assert [n["id"] for n in b["items"][0]["next"]] == ["in_progress", "waiting", "done", "cancelled"]

    # musteri baglantisi: oturumsuz gorur, gordugu tutari onaylar
    lk = (await cl.post(f"/v1/workorders/{wid}/link")).json()
    token = lk["url"].rsplit("/", 1)[1]
    assert lk["wa"].startswith("https://wa.me/905551112233?text=")
    cl.cookies.clear()
    v = (await cl.get(f"/v1/ie/{token}")).json()
    assert v["business"] == "Usta Servis" and v["total"] == "1.751 TL" and v["can_approve"] and "customer_phone" not in v
    assert (await cl.post(f"/v1/ie/{token}/approve", json={"total_kurus": 1})).status_code == 409
    assert (await cl.post(f"/v1/ie/{token}/approve", json={"total_kurus": 175100})).status_code == 200
    assert (await cl.get(f"/v1/ie/{token}")).json()["approved"] is True
    assert (await cl.get("/v1/ie/" + "x" * 30)).status_code == 404

    cl.cookies.set("n3_oturum", owner_cookie)
    d = (await cl.get(f"/v1/workorders/{wid}")).json()
    assert d["approved"] and [h["kind"] for h in d["history"]] == ["created", "link", "approved"]
    assert d["history"][-1]["by_customer"] is True
    # durum: bitmeden teslim olmaz; teslim edilince deftere aday
    assert (await cl.post(f"/v1/workorders/{wid}/status", json={"status": "delivered"})).status_code == 409
    for st in ("in_progress", "done", "delivered"):
        assert (await cl.post(f"/v1/workorders/{wid}/status", json={"status": st})).status_code == 200
    assert (await cl.put(f"/v1/workorders/{wid}", json={"title": "x"})).status_code == 409
    cb = (await cl.get("/v1/cashbook")).json()["book"]
    cand = next(c for c in cb["pending"] if c["source"] == "work_order")
    assert cand["amount_kurus"] == 175100 and cand["category"] == "İş emri"
    assert (await cl.post("/v1/cashbook/record", json={"source": "work_order", "ref_id": wid})).status_code == 200
    assert (await cl.get("/v1/cashbook")).json()["book"]["totals"]["income_kurus"] == 175100
    assert (await cl.get("/v1/workorders?closed=true")).json()["board"]["items"][0]["status"] == "delivered"

    # yabanci
    await _guest(cl)
    assert (await cl.get(f"/v1/workorders/{wid}")).status_code == 404
    assert (await cl.post(f"/v1/workorders/{wid}/status", json={"status": "cancelled"})).status_code == 404
