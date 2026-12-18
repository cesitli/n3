"""Platform yonetimi (plan adimi G). Veritabani tarafi: db/tests/017_admin_test.sql."""
from uuid import uuid4

import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import admin
from app.admin import DecideIn, ReportIn, RequestIn, TypeIn
from app.screens.compose import panel_screen


def test_report_input():
    r = ReportIn(target_kind="listing", target_id=uuid4(), reason="fraud", note="  kapora   istedi ")
    assert r.note == "kapora istedi"
    assert ReportIn(target_kind="review", target_id=uuid4(), reason="fake").note is None
    with pytest.raises(ValidationError):
        ReportIn(target_kind="person", target_id=uuid4(), reason="fraud")
    with pytest.raises(ValidationError):
        ReportIn(target_kind="listing", target_id=uuid4(), reason="spam")
    with pytest.raises(ValidationError):
        ReportIn(target_kind="listing", target_id=uuid4(), reason="other", note="x" * 301)


def test_decisions_need_reason():
    with pytest.raises(ValidationError):
        DecideIn(action="remove", reason="")
    with pytest.raises(ValidationError):
        DecideIn(action="delete_user", reason="neden")
    assert DecideIn(action="restore", reason="Düzeltildi").action == "restore"
    with pytest.raises(ValidationError):
        RequestIn(action="user.delete", target_id=uuid4(), reason="toplu")
    assert TypeIn(action="share").reason is None


def test_labels_cover_reasons_and_actions():
    assert set(admin.REASONS) == {"misleading", "fake", "inappropriate", "fraud", "other", "appeal"}
    assert "report.remove" in admin.ACTIONS and "request.execute" in admin.ACTIONS


def test_panel_admin_alert_only_for_admins():
    scr = panel_screen({"jobs": {}, "roles": [], "admin": {"roles": ["trust"], "reports_open": 3, "requests_pending": 1}})
    a = next(b for b in scr["blocks"] if b["id"] == "a_admin")
    assert a["href"] == "/yonetim" and "3 açık şikayet" in a["text"] and "1 onay bekleyen" in a["text"]
    assert not any(b["id"] == "a_admin" for b in panel_screen({"jobs": {}, "roles": []})["blocks"])


def test_routes_exist():
    from fastapi.testclient import TestClient

    from app.main import app
    c = TestClient(app)
    paths = set(c.get("/openapi.json").json()["paths"])
    page = c.get("/yonetim")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    for p in ("/v1/reports", "/v1/admin", "/v1/admin/reports/{report_id}/decide", "/v1/admin/requests",
              "/v1/admin/requests/{request_id}", "/v1/admin/types/{key}"):
        assert p in paths
