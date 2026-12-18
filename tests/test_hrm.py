"""Izin ve calisma plani (plan adimi I). Veritabani kurali: db/tests/019_hrm_test.sql."""
from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import hrm, modules, workspace
from app.agent.booking import TZ, _grid, grid, res_cfg
from app.agent.flow import FlowError
from app.assistant import actions as A
from app.screens.compose import panel_screen

CFG = {"days": [1, 2, 3, 4, 5, 6, 7], "open": "09:00", "close": "12:00", "step": 60, "min_notice": 0, "horizon_days": 30,
       "resources": [{"key": "ayse", "name": "Ayşe"}, {"key": "ece", "name": "Ece Kaya", "days": [1, 2, 3, 4, 5], "open": "10:00", "close": "12:00"}]}


def test_off_days_close_slots():
    d = datetime.now(TZ).date() + timedelta(days=3)
    now = datetime.now(TZ)
    assert _grid(CFG, d, 60, [], now)
    assert _grid({**CFG, "off": [d.isoformat()]}, d, 60, [], now) == []
    # kisinin izni yalniz onu kapatir; sayfanin kapali gunu herkesi
    r = res_cfg({**CFG, "off": ["2099-01-01"]}, {"key": "ayse", "off": [d.isoformat()]})
    assert set(r["off"]) == {"2099-01-01", d.isoformat()}
    cfg = {**CFG, "resources": [{**CFG["resources"][0], "off": [d.isoformat()]}, CFG["resources"][1]]}
    only_ayse = grid(cfg, d, 60, [], now, names=[], resource="ayse")
    assert only_ayse == []
    assert grid({**cfg, "off": [d.isoformat()]}, d, 60, [], now, names=[]) == []


def test_week_plan():
    t0 = date(2026, 12, 21)   # Pazartesi
    cfg = {**CFG, "off": ["2026-12-25"],
           "resources": [{**CFG["resources"][0], "off": ["2026-12-22"]}, CFG["resources"][1]]}
    w = hrm.week_plan(cfg, t0, {("ece", "2026-12-21"): 2}, {("ayse", "2026-12-22"): "excuse"})
    assert [d["label"] for d in w["days"]][:2] == ["Pzt 21", "Sal 22"]
    ayse, ece = w["rows"]
    assert ayse["cells"][1] == {"date": "2026-12-22", "state": "leave", "text": "Mazeret izni"}
    assert ayse["cells"][4]["state"] == "closed" and ece["cells"][4]["state"] == "closed"
    assert ece["cells"][0] == {"date": "2026-12-21", "state": "work", "text": "10–12", "bookings": 2}
    assert ece["cells"][5]["state"] == "rest"          # Cumartesi calismiyor
    solo = hrm.week_plan({k: v for k, v in CFG.items() if k != "resources"}, t0)
    assert [r["name"] for r in solo["rows"]] == ["İşletme"]


def test_inputs_and_labels():
    b = hrm.LeaveIn(start=date(2026, 12, 30), days=3, resource_key="ayse")
    assert b.end() == date(2027, 1, 1) and b.kind == "annual"
    with pytest.raises(ValidationError):
        hrm.LeaveIn(start=date(2026, 12, 30), days=62)
    with pytest.raises(ValidationError):
        hrm.RequestIn(start=date(2026, 12, 30), kind="closed")   # calisan isletmeyi kapatamaz
    with pytest.raises(ValidationError):
        hrm.RequestIn(start=date(2026, 12, 30), note="hastayim")  # sebep metni yok
    assert hrm.span(date(2026, 12, 21), date(2026, 12, 23)) == "21–23 Ara"
    assert hrm.span(date(2026, 12, 21), date(2026, 12, 21)) == "21 Ara Pzt"


def test_match_resource():
    assert hrm.match_resource(CFG, "ayse")["key"] == "ayse"
    assert hrm.match_resource(CFG, "Ece")["key"] == "ece"
    assert hrm.match_resource(CFG, "Zeynep") is None
    assert hrm.match_resource({**CFG, "resources": CFG["resources"] + [{"key": "ece2", "name": "Ece Demir"}]}, "Ece") is None


def test_module_perms_and_presets():
    acts = {a.name: a for a in modules.actions_for({"booking"})}
    assert {"hrm.week", "hrm.leaves", "hrm.leave_add"} <= set(acts) and acts["hrm.leave_add"].write
    ids = [p["id"] for p in modules.perms()]
    assert "hrm.read" in ids and "hrm.write" in ids
    assert "hrm.write" in workspace.preset("manager")
    assert "hrm.write" not in workspace.preset("staff") and "hrm.read" in workspace.preset("accountant")


def _page(caps=("booking",)):
    return A.Page(intent_id=uuid4(), listing_id=uuid4(), name="Salon", caps=list(caps), items=[], cfg=CFG)


def test_assistant_leave_check():
    tomorrow = (hrm.today() + timedelta(days=1)).isoformat()
    label, args = A._check_leave_add([_page()], {"who": "Ayşe", "start": tomorrow, "days": 2, "kind": "excuse"})
    assert args["resource_key"] == "ayse" and args["kind"] == "excuse" and args["days"] == 2 and "Ayşe" in label
    label, args = A._check_leave_add([_page()], {"who": "işletme", "start": tomorrow})
    assert args["resource_key"] is None and args["kind"] == "closed" and label.startswith("İşletme kapalı")
    for bad in ({"who": "Zeynep", "start": tomorrow}, {"who": "Ayşe", "start": "2000-01-01"},
                {"who": "Ayşe", "start": tomorrow, "days": 90}, {"who": "Ayşe", "start": "yarın"}):
        with pytest.raises(FlowError):
            A._check_leave_add([_page()], bad)
    with pytest.raises(FlowError):
        A._check_leave_add([_page(("order",))], {"who": "Ayşe", "start": tomorrow})
    cal = A.model_calendar([_page()])
    assert cal["bugun"].startswith(hrm.today().isoformat()) and cal["ekip"] == ["Ayşe", "Ece Kaya"]


def test_panel_hrm():
    s = panel_screen({"hrm": {"team": 2, "pending": 1, "off_today": 1}, "roles": []})
    ids = [b["id"] for b in s["blocks"]]
    assert "a_hrm" in ids and "hrm" in ids
    s = panel_screen({"roles": []})
    assert "hrm" not in [b["id"] for b in s["blocks"]]
