"""Asistan yonlendirici: model yalniz acik modullerin eylemlerini gorur; okuma hemen, yazma onayla calisir."""
import asyncio
import json
from uuid import uuid4

import pytest

from app import modules
from app.agent.flow import FlowError
from app.assistant import actions as A
from app.llm.fake import FakeProvider
from app.screens.compose import chat_screen

PAGE = A.Page(intent_id=uuid4(), listing_id=uuid4(), name="Köy Ürünleri", caps=["order", "quote"],
              items=["Süzme bal", "Tişört · M", "Tişört · L"], cfg={})


def test_every_action_has_a_handler():
    for m in modules.REGISTRY.values():
        for a in m.actions:
            assert (a.name in A.WRITE) if a.write else (a.name in A.READ), a.name


def test_model_sees_only_open_modules():
    names = [a["eylem"] for a in A.model_actions([PAGE])]
    assert "order.set_stock" in names and "order.requests" in names
    assert "booking.requests" not in names            # randevu kapali
    set_stock = next(a for a in A.model_actions([PAGE]) if a["eylem"] == "order.set_stock")
    assert set_stock["onay_gerekir"] is True and "item" in set_stock["arguman"]


def test_write_step_is_checked_and_needs_item_match():
    text, clean = A._check_set_stock([PAGE], {"item": "süzme bal", "stock": "0"})
    assert clean == {"item": "Süzme bal", "stock": 0} and "Süzme bal" in text
    with pytest.raises(FlowError):   # iki secenek de uyuyor: belirsiz
        A._check_set_stock([PAGE], {"item": "Tişört", "stock": 3})
    with pytest.raises(FlowError):
        A._check_set_stock([PAGE], {"item": "Süzme bal", "stock": -1})
    with pytest.raises(FlowError):   # siparis kapali sayfa
        A._check_set_stock([A.Page(PAGE.intent_id, PAGE.listing_id, "x", ["booking"], ["Süzme bal"])],
                           {"item": "Süzme bal", "stock": 1})


class _Conn:
    """Yalniz plan kaydini taklit eder (yazma adimi calismaz, saklanir)."""
    def __init__(self):
        self.saved = []

    async def execute(self, sql, params=None):
        self.saved.append((sql, params))

        class _C:
            async def fetchone(self_inner):
                return {"id": uuid4()}
        return _C()


def test_handle_unknown_action_dropped_and_write_becomes_plan():
    conn = _Conn()
    o = asyncio.run(A.handle(conn, uuid4(), [PAGE], [{"action": "wallet.pay", "args": {}},
                                                     {"action": "order.set_stock", "args": {"item": "Süzme bal", "stock": 0}}]))
    assert [b["type"] for b in o.blocks] == ["plan"]
    assert o.blocks[0]["steps"] == ["Süzme bal stoğu: 0"]
    assert len(conn.saved) == 1 and "assistant_plan" in conn.saved[0][0]
    assert chat_screen(o.blocks)["blocks"][0]["type"] == "plan"


def test_fake_model_routes_manage_only_with_actions():
    ctx = {"ilk_cumle": "Süzme bal stoğum bitti", "eylemler": A.model_actions([PAGE]), "sunulanlar": PAGE.items}
    out = json.loads(asyncio.run(FakeProvider().complete_json("", json.dumps(ctx), purpose="converse")).text)
    assert out["kind"] == "manage"
    assert out["steps"] == [{"action": "order.set_stock", "args": {"item": "Süzme bal", "stock": 0}}]
    out = json.loads(asyncio.run(FakeProvider().complete_json(
        "", json.dumps({"ilk_cumle": "Süzme bal stoğum bitti"}), purpose="converse")).text)
    assert out["kind"] != "manage"
