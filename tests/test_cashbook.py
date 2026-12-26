"""Gelir-gider defteri. Veritabani kurali: db/tests/022_cashbook_test.sql; uctan uca: N3_TEST_ADMIN_URL ile."""
from datetime import date, timedelta
from uuid import uuid4

import psycopg
import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import cashbook, modules, workspace
from app.agent.flow import FlowError
from app.assistant import actions as A
from app.screens.compose import panel_screen
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)


def test_amounts_are_what_the_business_wrote():
    assert cashbook.to_kurus("1.250,50") == 125050
    assert cashbook.to_kurus("1250,5") == 125050
    assert cashbook.to_kurus("1250.50") == 125050
    assert cashbook.to_kurus("12.500") == 1250000            # Turkce binlik nokta
    assert cashbook.to_kurus("450 TL") == 45000 and cashbook.to_kurus("₺ 99") == 9900
    assert cashbook.to_kurus(1250) == 125000 and cashbook.to_kurus(12.5) == 1250
    for bad in ("", "0", "-5", "1,234,5", "12,345", "1,250.50", "abc", "1.2.3", "10000001", "1,999", True, 0.001):
        with pytest.raises(ValueError):
            cashbook.to_kurus(bad)


def test_tl_format():
    assert cashbook.tl(125050) == "1.250,50 TL"
    assert cashbook.tl(100000) == "1.000 TL"
    assert cashbook.tl(-5) == "−0,05 TL"
    assert cashbook.tl(1500, sign=True) == "+15 TL" and cashbook.tl(0, sign=True) == "0 TL"


def test_month_range():
    assert cashbook.month_range("2026-02") == (date(2026, 2, 1), date(2026, 2, 28))
    assert cashbook.month_range("2028-02")[1] == date(2028, 2, 29)
    assert cashbook.month_range("2026-12") == (date(2026, 12, 1), date(2026, 12, 31))
    assert cashbook.month_range(None)[0] == cashbook.today().replace(day=1)
    assert cashbook._shift(date(2026, 12, 1), 1) == "2027-01" and cashbook._shift(date(2026, 1, 1), -1) == "2025-12"
    for bad in ("2026-13", "26-12", "2026/12", "1999-01"):
        with pytest.raises(FlowError):
            cashbook.month_range(bad)


def test_entry_in():
    e = cashbook.EntryIn(kind="expense", amount="12.500,50", category="  Kira  ", note=" Aralık ")
    assert e.kurus() == 1250050 and e.category == "Kira" and e.note == "Aralık" and e.occurred_on is None
    with pytest.raises(ValidationError):
        cashbook.EntryIn(kind="gift", amount="1", category="x")
    with pytest.raises(ValidationError):
        cashbook.EntryIn(kind="income", amount="0", category="x")
    with pytest.raises(ValidationError):
        cashbook.EntryIn(kind="income", amount="5", category="https://kotu.example")
    with pytest.raises(ValidationError):
        cashbook.EntryIn(kind="income", amount="5", category="x", occurred_on=cashbook.today() + timedelta(days=5))
    with pytest.raises(ValidationError):   # istemci tutar gonderemez: cekirdek isin kendisinden okur
        cashbook.RecordIn(source="order", ref_id=uuid4(), amount="1")


def test_categories_grow_with_use():
    c = cashbook.categories({"expense": ["Kargo", "kira"]})
    assert c["expense"][:2] == ["Kargo", "kira"] and "Kira" not in c["expense"]   # tekrar yok (katlanmis)
    assert "Mal alımı" in c["expense"] and c["income"][0] == "Satış"
    assert cashbook.match_category(c["expense"], "KİRA") == "kira"
    assert cashbook.match_category(c["expense"], "kırtasiye") == "Kırtasiye"      # yeni kategori
    assert cashbook.match_category(c["expense"], "") is None


def test_totals():
    t = cashbook.totals([{"kind": "income", "category": "Satış", "total_kurus": 120000, "entries": 2},
                         {"kind": "expense", "category": "Kira", "total_kurus": 1250050, "entries": 1}])
    assert t["income"] == "1.200 TL" and t["expense"] == "12.500,50 TL" and t["net_kurus"] == -1130050
    assert t["net"] == "−11.300,50 TL" and t["by_category"]["expense"][0]["category"] == "Kira"


def test_csv_cells_are_not_formulas():
    assert cashbook._cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and cashbook._cell("-5") == "'-5"
    assert cashbook._cell("Kira") == "Kira" and cashbook._cell(None) == ""
    assert cashbook._num(125050) == "1250,50" and cashbook._num(-5) == "-0,05"


def test_module_perms_and_accountant():
    m = modules.get("cashbook")
    assert m and m.kind == "business" and "022_cashbook.sql" in m.migrations
    assert {"cashbook.read", "cashbook.write"} <= {p["id"] for p in modules.perms()}
    assert "cashbook.read" in workspace.preset("accountant") and "cashbook.write" not in workspace.preset("accountant")
    acts = {a.name: a for a in modules.actions_for({"order"})}
    assert "cashbook.month" in acts and acts["cashbook.add"].write


def test_panel():
    s = panel_screen({"cashbook": {"month_label": "Aralık 2026", "income": "1.200 TL", "expense": "500 TL",
                                   "net": "+700 TL", "net_kurus": 70000, "pending": 2}, "roles": []})
    ids = [b["id"] for b in s["blocks"]]
    assert "cashbook" in ids and "a_cashbook" in ids
    assert "cashbook" not in [b["id"] for b in panel_screen({"roles": []})["blocks"]]


def _page():
    return A.Page(intent_id=uuid4(), listing_id=uuid4(), name="Bal Evi", caps=["order"], items=["Bal"], cfg={})


class _NoDb:
    async def execute(self, *a, **k):
        raise AssertionError("cagrilmamali")

    def transaction(self):
        raise psycopg.errors.UndefinedFunction()


async def test_assistant_add_check():
    label, args = await A._check_cashbook_add(_NoDb(), uuid4(), [_page()],
                                              {"kind": "expense", "amount": "12.500", "category": "kira", "note": "Aralık"})
    assert args["amount_kurus"] == 1250000 and args["category"] == "Kira" and args["date"] == cashbook.today().isoformat()
    assert label == "Gider: Kira · 12.500 TL · “Aralık”"
    _, args = await A._check_cashbook_add(_NoDb(), uuid4(), [_page()], {"kind": "income", "amount": 300, "category": None})
    assert args["category"] == "Diğer gelir"
    for bad in ({"kind": "expense", "amount": None, "category": "Kira"},          # tutar soylenmediyse tahmin yok
                {"kind": "expense", "amount": "çok", "category": "Kira"},
                {"kind": "x", "amount": "5", "category": "Kira"},
                {"kind": "expense", "amount": "5", "category": "Kira", "date": (cashbook.today() + timedelta(days=2)).isoformat()}):
        with pytest.raises(FlowError):
            await A._check_cashbook_add(_NoDb(), uuid4(), [_page()], bad)


# ---------------------------------------------------------------------------
# Uctan uca (022 yuklu test veritabani)
# ---------------------------------------------------------------------------
SETUP = {
    "contact": {"phone": "0362 123 45 67"},
    "business_name": "Defter Kuaför", "business_type": "kuafor",
    "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}],
    "days": [1, 2, 3, 4, 5, 6, 7], "open": "08:00", "close": "22:00", "step": 30, "capacity": 1,
    "horizon_days": 14, "min_notice": 0, "place": {"city": "Sinop", "district": "Boyabat"},
}


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_cashbook_end_to_end(client):  # noqa: F811
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regclass('core.cashbook_entries')").fetchone()[0]:
            pytest.skip("022_cashbook.sql yuklu degil")
    cl = client
    await _guest(cl)
    owner_cookie = cl.cookies.get("n3_oturum")
    # sayfa yokken: defter bos, yazilamaz
    assert (await cl.get("/v1/cashbook")).json() == {"pages": [], "book": None}
    assert (await cl.post("/v1/cashbook/entries", json={"kind": "income", "amount": "5", "category": "Satış"})).status_code == 409

    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]

    v = (await cl.get("/v1/cashbook")).json()
    assert v["listing_id"] == lid and v["book"]["entries"] == [] and v["book"]["can_write"]
    assert "Kira" in v["book"]["categories"]["expense"]

    r = await cl.post("/v1/cashbook/entries", json={"kind": "expense", "amount": "12.500,50", "category": "Kira",
                                                    "method": "transfer", "note": "Aralık"})
    assert r.status_code == 200, r.text
    rent = r.json()["id"]
    r = await cl.post("/v1/cashbook/entries", json={"kind": "income", "amount": "2000", "category": "Hizmet"})
    assert r.status_code == 200, r.text
    v = (await cl.get("/v1/cashbook")).json()["book"]
    assert v["totals"]["income_kurus"] == 200000 and v["totals"]["expense_kurus"] == 1250050
    assert v["totals"]["net"] == "−10.500,50 TL" and len(v["entries"]) == 2

    # duzeltme: ters kayit; ikinci kez olmaz
    assert (await cl.post(f"/v1/cashbook/entries/{rent}/reverse")).status_code == 200
    assert (await cl.post(f"/v1/cashbook/entries/{rent}/reverse")).status_code == 409
    v = (await cl.get("/v1/cashbook")).json()["book"]
    assert v["totals"]["expense_kurus"] == 0 and len(v["entries"]) == 3
    assert next(e for e in v["entries"] if e["id"] == rent)["reversed"]

    # deftere yaz: yazilacak is yoksa 409 (tutar istemciden gelmez)
    assert (await cl.post("/v1/cashbook/record", json={"source": "order", "ref_id": str(uuid4())})).status_code == 409

    # donem dokumu
    r = await cl.get("/v1/cashbook/export")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    body = r.text.lstrip("\ufeff")
    assert body.splitlines()[0].startswith("Tarih;Tür;Kategori;Tutar (TL)")
    assert "-12500,50" in body and "12500,50" in body and "Ters kayıt" in body and "2000,00" in body

    # panel: bu ayin ozeti
    p = (await cl.get("/v1/me")).json()
    assert p["cashbook"]["income"] == "2.000 TL" and p["cashbook"]["net"] == "+2.000 TL"
    # defter ayri kart degil: isletme rolunun akordeonunda
    roles = next(b for b in p["screen"]["blocks"] if b["id"] == "roles")["data"]
    assert "cashbook" in [t["id"] for r in roles for t in r.get("tools") or []]

    # yabanci: ne gorur ne yazar
    await _guest(cl)
    assert (await cl.get("/v1/cashbook")).json() == {"pages": [], "book": None}
    assert (await cl.get(f"/v1/cashbook?listing_id={lid}")).status_code == 404
    assert (await cl.get(f"/v1/cashbook/export?listing_id={lid}")).status_code == 403
    assert (await cl.post("/v1/cashbook/entries", json={"listing_id": lid, "kind": "income", "amount": "5",
                                                        "category": "Satış"})).status_code == 403
    assert (await cl.post(f"/v1/cashbook/entries/{rent}/reverse")).status_code in (403, 409)

    # muhasebeci (cashbook.read): gorur, dokum alir, yazamaz
    acc_cookie = cl.cookies.get("n3_oturum")
    with psycopg.connect(ADMIN, autocommit=True) as c:
        owner = c.execute("SELECT owner_id FROM core.nodes WHERE id = %s", (lid,)).fetchone()[0]
        acc = c.execute("""SELECT n.id FROM core.nodes n WHERE n.kind = 'person' AND n.id <> %s
                             ORDER BY n.created_at DESC LIMIT 1""", (owner,)).fetchone()[0]
        mid = c.execute("""INSERT INTO core.members (owner_id, listing_id, member_id, label, role, perms, status,
                                                     invite_expires, accepted_at, access_until)
                           VALUES (%s, %s, %s, 'Mali müşavir', 'accountant', '{cashbook.read}', 'active', now(), now(),
                                   now() + interval '30 days') RETURNING id""", (owner, lid, acc)).fetchone()[0]
    assert acc_cookie
    r = await cl.get(f"/v1/memberships/{mid}/cashbook")
    assert r.status_code == 200, r.text
    assert r.json()["can_write"] is False and r.json()["pending"] == [] and r.json()["totals"]["income_kurus"] == 200000
    assert (await cl.get(f"/v1/memberships/{mid}")).json()["cashbook"] is True
    assert (await cl.get(f"/v1/cashbook/export?listing_id={lid}")).status_code == 200
    assert (await cl.post("/v1/cashbook/entries", json={"listing_id": lid, "kind": "income", "amount": "5",
                                                        "category": "Satış"})).status_code == 403
    cl.cookies.clear()
    cl.cookies.set("n3_oturum", owner_cookie)
    assert (await cl.get("/v1/cashbook")).json()["listing_id"] == lid
