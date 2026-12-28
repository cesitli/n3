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
    bos = panel_screen({"jobs": {}, "roles": [], "admin": {"roles": ["trust"]}})      # bekleyen is yokken de Yonetim'e yol kalir
    assert next(b for b in bos["blocks"] if b["id"] == "a_admin")["href"] == "/yonetim"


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
    assert S.rule_view(ok, step=True)["rows"][-1]["value"] == "ücretsiz"      # yayin adiminda fiyatsiz tur ucretsizdir

    import json
    from pathlib import Path
    seed = json.loads((Path(__file__).parents[1] / "db/seed/credit.json").read_text())["policy"]
    seed.pop("packages_kurus")                       # paketler ayri bolumde (app/admin/packages.py)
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


def _cat():
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parents[1] / "db/seed/payments.json").read_text())


def _psp_settings(monkeypatch, **kw):
    from app.admin import psp
    from app.config import Settings
    s = Settings(_env_file=None, **{"psp": "off", "paytr_merchant_id": "", "paytr_merchant_key": "", "paytr_merchant_salt": "",
                                    "iyzico_api_key": "", "iyzico_secret_key": "", "iyzico_base_url": "https://api.iyzipay.com",
                                    "payments_database_url": "", "psp_test_mode": False, **kw})
    monkeypatch.setattr(psp, "get_settings", lambda: s)
    monkeypatch.setattr("app.payments.get_settings", lambda: s)
    return psp


def test_payment_settings_rules_and_state(monkeypatch):
    from app.agent.flow import FlowError
    psp, cat = _psp_settings(monkeypatch), _cat()
    # .env secimi ayni bicimde: kapaliyken PayTR asil, iyzico yedek, ikisi de kapali
    r = psp.env_rules(cat)
    assert (r["primary"], r["backup"]) == ("paytr", "iyzico") and not any(p["enabled"] for p in r["providers"].values())
    on = {"primary": "paytr", "backup": "iyzico", "providers": {
        "paytr": {"enabled": True, "test_mode": False, "methods": ["card"]},
        "iyzico": {"enabled": True, "test_mode": True, "methods": ["card"]}}}
    assert psp.check_rules(psp.PaymentRules(**on)) == on
    # eksik anahtar adiyla soylenir, degeri soylenmez; test modu uyarisi
    assert "N3_PAYTR_MERCHANT_KEY" in psp.problems("paytr", "PayTR", on["providers"]["paytr"])[0]
    assert psp._state("paytr", on, ["x"])["level"] == "bad" and psp._state("paytr", on, [])["level"] == "ok"
    assert any("yalnız yöneticiler" in w for w in psp.warnings(on, cat))
    changed = {x["label"]: x.get("before") for x in psp.rows(on, cat, r)}
    assert changed == {"Asıl kuruluş": None, "Yedek kuruluş": None, "PayTR": "kapalı", "iyzico": "kapalı"}
    for bad in ({**on, "backup": "paytr"}, {**on, "backup": None},
                {**on, "providers": {**on["providers"], "paytr": {"enabled": True, "test_mode": False, "methods": []}}},
                {**on, "providers": {**on["providers"], "iyzico": {"enabled": True, "test_mode": False, "methods": ["eft"]}}}):
        with pytest.raises(FlowError):
            psp.check_rules(psp.PaymentRules(**bad))
    with pytest.raises(ValidationError):
        psp.PaymentRules(**{**on, "secret": "x"})
    # iyzico'da ortami adres belirler: ayarla uyusmazsa hazir degil
    psp = _psp_settings(monkeypatch, iyzico_api_key="k", iyzico_secret_key="s", payments_database_url="x")
    assert "canlı ortamı" in psp.problems("iyzico", "iyzico", on["providers"]["iyzico"])[0]
    psp = _psp_settings(monkeypatch, iyzico_api_key="k", iyzico_secret_key="s", payments_database_url="x",
                        iyzico_base_url="https://sandbox-api.iyzipay.com")
    assert psp.problems("iyzico", "iyzico", on["providers"]["iyzico"]) == []


IBAN = "TR330006100519786457841326"         # ornek: saglamasi dogru, gercek hesap degil


def test_transfer_account_rules(monkeypatch):
    """Dogrudan havale hesabi (074): IBAN bankadaki gibi yazilir, saglamasi denetlenir; degisen satir onaylayana gorunur."""
    from app.agent.flow import FlowError
    psp, cat = _psp_settings(monkeypatch), _cat()
    base = {"primary": "paytr", "backup": None, "providers": {"paytr": {"enabled": False, "test_mode": False, "methods": ["card"]}}}
    t = {"enabled": True, "iban": "tr33 0006 1005 1978 6457 8413 26", "holder": "Deneme A.Ş.", "bank": "Deneme Bankası", "wait_days": 3, "qr": None}
    ok = psp.check_rules(psp.PaymentRules(**base, transfer=t))
    assert ok == {**base, "transfer": {**t, "iban": IBAN}} and "transfer" not in psp.check_rules(psp.PaymentRules(**base))
    for bad, word in (({"iban": IBAN[:-1] + "7"}, "IBAN"), ({"iban": "DE89370400440532013000"}, "IBAN"), ({"holder": " "}, "Alıcı"),
                      ({"wait_days": 0}, "gün"), ({"qr": "data:image/svg+xml;base64,PHN2Zz4="}, "Karekod"), ({"qr": "data:image/png;base64,AAAA"}, "Karekod")):
        with pytest.raises(FlowError, match=word):
            psp.check_rules(psp.PaymentRules(**base, transfer={**t, **bad}))
    new = {**ok, "transfer": {**ok["transfer"], "iban": "TR320010009999901234567890"}}
    assert [x for x in psp.rows(new, cat, ok) if "before" in x] == [
        {"label": "IBAN", "value": "TR32 0010 0099 9990 1234 5678 90", "before": "TR33 0006 1005 1978 6457 8413 26"}]
    w = " ".join(psp.warnings(ok, cat))
    assert "bankadan denetle" in w and "kimse kredi yükleyemez" not in w


async def test_payment_connection_check(monkeypatch):
    import httpx
    psp = _psp_settings(monkeypatch)
    assert not (await psp.check("paytr"))["ok"]            # anahtar yok: disariya istek gitmez
    psp = _psp_settings(monkeypatch, paytr_merchant_id="1", paytr_merchant_key="GIZLI", paytr_merchant_salt="TUZ",
                        iyzico_api_key="k", iyzico_secret_key="GIZLI")

    async def ask(key, reply, status=200):
        def h(req):
            assert b"GIZLI" not in req.content and b"TUZ" not in req.content
            return httpx.Response(status, **reply)
        async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as c:
            return await psp.check(key, c)

    assert (await ask("paytr", {"json": {"status": "error", "err_no": "004", "err_msg": "basarili odeme bulunamadi"}}))["ok"]
    r = await ask("paytr", {"json": {"status": "error", "err_no": "002", "err_msg": "paytr_token gecersiz"}})
    assert not r["ok"] and "paytr_token gecersiz" in r["text"]
    assert not (await ask("paytr", {"text": "<html>"}))["ok"]
    assert (await ask("iyzico", {"json": {"status": "failure", "errorCode": "5087", "errorMessage": "yok"}}))["ok"]
    assert not (await ask("iyzico", {"json": {"status": "failure", "errorCode": "1001", "errorMessage": "api bilgileri bulunamadı"}}))["ok"]
