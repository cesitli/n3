"""Isletme alani: uyelik ve izinler (plan adimi F). Veritabani tarafi: db/tests/016_members_test.sql."""
import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import modules, workspace
from app.screens.compose import panel_screen
from app.workspace import MemberIn


def test_perms_come_from_modules():
    ids = [p["id"] for p in modules.perms()]
    assert ids == ["booking.read", "booking.write", "order.read", "package.read", "package.write", "workorder.read",
                   "workorder.write", "hrm.read", "hrm.write", "cashbook.read", "cashbook.write"]   # randevu ve kiralama ayni izni paylasir
    assert workspace.preset("manager") == ids
    assert workspace.preset("staff") == ["booking.read", "booking.write", "package.read", "package.write",
                                         "workorder.read", "workorder.write"]
    assert workspace.preset("accountant") == ["booking.read", "order.read", "package.read", "workorder.read", "hrm.read",
                                              "cashbook.read"]
    assert [r["id"] for r in workspace.roles()] == ["manager", "staff", "accountant"]


def test_member_in_rules():
    m = MemberIn(label="  Ayşe  ", role="staff", resource_key="ayse")
    assert m.label == "Ayşe" and m.perms == ["booking.read", "booking.write", "package.read", "package.write",
                                         "workorder.read", "workorder.write"]
    assert m.until() is None
    # yazma izni okumayi da getirir; bilinmeyen izin reddedilir
    assert set(MemberIn(label="A", role="manager", perms=["booking.write"]).perms) == {"booking.write", "booking.read"}
    with pytest.raises(ValidationError):
        MemberIn(label="A", role="manager", perms=["admin.write"])
    # muhasebeci yalniz gorur ve erisimi sureli
    acc = MemberIn(label="Mali müşavir", role="accountant", perms=["booking.write", "order.read"])
    assert set(acc.perms) == {"order.read", "booking.read"}
    assert acc.access_days == 30 and acc.until() is not None
    # ekipten kisi yalniz calisana baglanir
    assert MemberIn(label="A", role="manager", resource_key="ayse").resource_key is None
    with pytest.raises(ValidationError):
        MemberIn(label="0532 111 22 33", role="staff")
    with pytest.raises(ValidationError):
        MemberIn(label="A", role="owner")
    with pytest.raises(ValidationError):
        MemberIn(label="A", role="staff", perms=[])


def test_token_hash_and_url():
    assert len(workspace.token_hash("x" * 32)) == 32
    assert workspace.invite_url("abc").endswith("/davet/abc")


def test_panel_shows_workspaces_for_member():
    ws = [{"id": "1", "business": "Selin Kuaför", "role_label": "Çalışan", "perms": ["booking.read"]}]
    scr = panel_screen({"jobs": {}, "roles": [], "workspaces": ws})
    types = [b["type"] for b in scr["blocks"]]
    assert "workspaces" in types and types.index("workspaces") < types.index("memories")
    assert scr["screen"] == "panel.business"
    assert "workspaces" not in [b["type"] for b in panel_screen({"jobs": {}, "roles": []})["blocks"]]


def test_team_module_and_action():
    assert modules.get("team").kind == "business"
    assert modules.action("team.members") is not None
    from app.assistant.actions import READ
    assert "team.members" in READ
