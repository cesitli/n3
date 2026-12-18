"""Stok ve tedarik (plan adimi I-2). Veritabani kurali: db/tests/020_stock_test.sql."""
from uuid import uuid4

import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import modules, stock
from app.agent.flow import FlowError
from app.assistant import actions as A
from app.screens.compose import panel_screen


def test_low_rule():
    assert stock.low(3, 3, 5) and stock.low(10, 2, 5)          # alinabilir adet sinirda (bekleyen siparis tutuyor)
    assert not stock.low(10, 10, 5)
    assert not stock.low(None, None, 5) and not stock.low(3, 3, None)


def test_inputs():
    s = stock.SupplierIn(name="  Arıcı   Mehmet ", phone="0555 111 22 33", note=" her salı ")
    assert s.name == "Arıcı Mehmet" and s.phone == "+905551112233" and s.note == "her salı"
    with pytest.raises(ValidationError):
        stock.SupplierIn(name="x", phone="123")
    with pytest.raises(ValidationError):
        stock.MoveIn(item="Bal", kind="sell", qty=1)
    with pytest.raises(ValidationError):
        stock.MoveIn(item="Bal", kind="restock", qty=-1)
    assert stock.MoveIn(item="Bal", kind="count", qty=0).qty == 0


def test_supplier_text_has_no_quantity_guess():
    t = stock.supplier_text("Bal Evi", [{"name": "Bal · 1 kg", "stock": 4, "available": 2}])
    assert "Bal · 1 kg: ... adet (elimde 2 kaldı)" in t and t.startswith("Merhaba, Bal Evi")


def test_match_item():
    items = [{"name": "Bal · 1 kg"}, {"name": "Bal · 500 g"}, {"name": "Reçel"}]
    assert stock.match_item(items, "reçel")["name"] == "Reçel"
    assert stock.match_item(items, "bal · 1 kg")["name"] == "Bal · 1 kg"
    assert stock.match_item(items, "bal") is None                 # iki bal: sor
    assert stock.match_item(items, "") is None


def _page(caps=("order",)):
    return A.Page(intent_id=uuid4(), listing_id=uuid4(), name="Bal Evi", caps=list(caps), items=["Bal · 1 kg", "Reçel"], cfg={})


def test_assistant_stock_move_check():
    label, args = A._check_stock_move([_page()], {"item": "reçel", "kind": "restock", "qty": "12"})
    assert args == {"listing_id": args["listing_id"], "item": "Reçel", "kind": "restock", "qty": 12} and "12 adet geldi" in label
    label, args = A._check_stock_move([_page()], {"item": "Reçel", "kind": "count", "qty": 0})
    assert args["qty"] == 0 and "sayımda 0" in label
    for bad in ({"item": "Ekmek", "kind": "restock", "qty": 1}, {"item": "Reçel", "kind": "sell", "qty": 1},
                {"item": "Reçel", "kind": "waste", "qty": 0}, {"item": "Reçel", "kind": "restock", "qty": "çok"}):
        with pytest.raises(FlowError):
            A._check_stock_move([_page()], bad)
    with pytest.raises(FlowError):
        A._check_stock_move([_page(("booking",))], {"item": "Reçel", "kind": "restock", "qty": 1})


def test_module_and_panel():
    acts = {a.name: a for a in modules.actions_for({"order"})}
    assert "stock.levels" in acts and acts["stock.move"].write
    s = panel_screen({"stock": {"tracked": 3, "low": 1, "low_items": ["Bal · 1 kg"]}, "roles": []})
    ids = [b["id"] for b in s["blocks"]]
    assert "a_stock" in ids and "stock" in ids
    assert "stock" not in [b["id"] for b in panel_screen({"roles": []})["blocks"]]
