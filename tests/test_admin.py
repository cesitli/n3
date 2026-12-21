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
    paths = set(c.app.openapi()["paths"])
    page = c.get("/yonetim")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    for p in ("/v1/reports", "/v1/admin", "/v1/admin/reports/{report_id}/decide", "/v1/admin/requests",
              "/v1/admin/requests/{request_id}", "/v1/admin/types/{key}"):
        assert p in paths


def test_settings_rules_and_policy():
    from pydantic import TypeAdapter

    from app.admin import settings as S
    from app.agent.flow import FlowError

    rule = TypeAdapter(S.PriceProposeIn)
    ok = {"kind": "by_key", "field": "source", "amounts": {"booking": 1000, "order": 2500}, "default_kurus": None}
    assert rule.validate_python({"rule": ok, "reason": "deneme"}).rule.model_dump() == ok
    for bad in ({"kind": "fixed", "amount_kurus": 10.5}, {"kind": "fixed", "amount_kurus": "50"}, {"kind": "free"},
                {"kind": "percent", "bps": 500, "min_kurus": 200, "max_kurus": 100}, {**ok, "amounts": {}}, {**ok, "field": "ad"}):
        with pytest.raises(ValidationError):
            rule.validate_python({"rule": bad, "reason": "deneme"})
    # onaylayan her tutari gorur (aralik degil)
    assert S.rule_view(ok)["rows"] == [{"label": "Randevu", "value": "10 TL"}, {"label": "Sipariş", "value": "25 TL"},
                                       {"label": "Listede olmayanlar", "value": "satışa kapalı"}]

    import json
    from pathlib import Path
    seed = json.loads((Path(__file__).parents[1] / "db/seed/credit.json").read_text())["policy"]
    assert set(seed) == {f["key"] for f in S.POLICY_FIELDS} == set(S.PolicyRules.model_fields)
    assert S.check_policy(S.PolicyRules(**seed)) == seed
    shown = {r["label"]: r["value"] for r in S.policy_rows(seed)}
    assert shown["KDV oranı"] == "%20" and shown["Kredinin geçerlilik süresi"] == "süresiz"
    with pytest.raises(FlowError):
        S.check_policy(S.PolicyRules(**{**seed, "daily_topup_kurus": 100}))


def test_settings_type_options():
    from app.admin import settings as S
    from app.catalog import current

    opts = S.type_options()
    by = {o["key"]: o for o in opts}
    assert by["boya"]["group"] == by["ev_hizmetleri"]["group"] == "Ev hizmetleri"
    assert "alt türleriyle" in by["ev_hizmetleri"]["label"] and by["ilaclama"]["label"] == "İlaçlama"
    assert by["ozel_ders"]["label"] == "Özel ders / kurs"
    # ust turuyle ayni adi tasiyan alt tur tekrarlanmaz; onun fiyati ustten gelir
    assert "ozel_ders" in by and "ders" not in by and "ders" in current().types
    # grup bitisik, ust tur grubunun basinda
    groups = [o["group"] for o in opts]
    assert len(set(groups)) == sum(1 for i, g in enumerate(groups) if i == 0 or groups[i - 1] != g)
    # onaylayan, listede olmayan anahtari da adiyla gorur
    view = S.rule_view({"kind": "by_key", "field": "type_key", "amounts": {"ders": 1000, "boya": 2000}, "default_kurus": 500})
    assert {r["label"]: r["value"] for r in view["rows"]} == {"Boyacı": "20 TL", "Özel ders / kurs": "10 TL", "Listede olmayanlar": "5 TL"}
    # kalem neye gore fiyatlanabiliyorsa yalniz o secenekler
    assert S._bases(["type_key"]) == (["fixed", "by_key"], ["type_key"])
    assert S._bases(None)[0] == ["fixed", "percent", "by_key"]


def test_settings_roles_and_alert():
    from app.admin.settings import RolesIn

    assert set(admin.ROLE_LABELS) == set(admin.ROLE_HELP)
    assert RolesIn(roles=[], reason="ayrıldı").roles == []
    with pytest.raises(ValidationError):
        RolesIn(roles=["root"], reason="deneme")
    scr = panel_screen({"jobs": {}, "roles": [], "admin": {"roles": ["finance"], "settings_waiting": 2}})
    a = next(b for b in scr["blocks"] if b["id"] == "a_admin")
    assert a["href"] == "/yonetim/ayarlar" and "2 fiyat önerisi" in a["text"]
