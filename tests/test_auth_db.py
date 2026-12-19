"""Sifreyle giris, iki asamali giris, cikis (001..028 yuklu PostgreSQL). Ortam: tests/test_flow_db.py."""
import pytest

from tests.test_phone_db import ADMIN, _code, _guest, _intent, _job_ids, _me, _phone
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_phone_db import client  # noqa: F401,F811

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")

PW = "gizli-sifre-42"


async def _account(cl, pw=PW):
    """Misafir -> SMS ile dogrula -> sifre belirle. (numara, hesabin isi)"""
    num = _phone()
    await _guest(cl)
    job = await _intent(cl, "Klimam soğutmuyor")
    await cl.post("/v1/phone/start", json={"phone": num})
    v = (await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})).json()
    assert v["status"] == "linked" and v["needs_password"] is True
    r = await cl.post("/v1/me/password", json={"password": pw})   # SMS'ten hemen sonra: eski sifre sorulmaz
    assert r.status_code == 200, r.text
    return num, job


async def test_password_login_and_logout_restores_guest(client):
    cl = client
    num, job = await _account(cl)
    acc = (await _me(cl))["account"]
    assert acc["has_password"] is True and acc["two_factor"] is False

    # arkadasin cihazi: kendi misafir isi var
    await _guest(cl)
    friend_job = await _intent(cl, "Mutfak musluğum damlatıyor")
    r = await cl.post("/v1/session/login", json={"phone": num, "password": "yanlis-sifre"})
    assert r.status_code == 401
    r = await cl.post("/v1/session/login", json={"phone": num, "password": PW})
    assert r.status_code == 200 and r.json()["status"] == "ok", r.text
    ids = await _job_ids(cl)
    assert job in ids and friend_job not in ids          # arkadasin isi hesaba karismaz
    # cikis: arkadasin misafir oturumu geri gelir
    r = await cl.post("/v1/session/logout")
    assert r.json()["guest"] == "restored"
    assert (await _me(cl))["verified"] is False
    assert friend_job in await _job_ids(cl)


async def test_unknown_number_and_lockout(client):
    cl = client
    await _guest(cl)
    r = await cl.post("/v1/session/login", json={"phone": _phone(), "password": PW})
    assert r.status_code == 401 and r.json()["detail"] == "Numara ya da şifre yanlış."
    num, _ = await _account(cl)
    await _guest(cl)
    for _ in range(5):
        assert (await cl.post("/v1/session/login", json={"phone": num, "password": "yanlis-sifre"})).status_code == 401
    r = await cl.post("/v1/session/login", json={"phone": num, "password": PW})
    assert r.status_code == 429      # kilitli: dogru sifre de 15 dk kabul edilmez


async def test_change_password_needs_current(client):
    cl = client
    num, _ = await _account(cl)
    await _guest(cl)
    await cl.post("/v1/session/login", json={"phone": num, "password": PW, "remember": True})
    r = await cl.post("/v1/me/password", json={"password": "yeni-sifre-99"})
    assert r.status_code == 403
    r = await cl.post("/v1/me/password", json={"password": "yeni-sifre-99", "current": PW})
    assert r.status_code == 200
    assert (await cl.post("/v1/me/password", json={"password": "aaaaaaaa", "current": "yeni-sifre-99"})).status_code == 422


async def test_two_factor(client):
    cl = client
    num, job = await _account(cl)
    assert (await cl.post("/v1/me/two-factor", json={"on": True, "password": "yanlis"})).status_code == 403
    assert (await cl.post("/v1/me/two-factor", json={"on": True, "password": PW})).status_code == 200

    await _guest(cl)
    r = await cl.post("/v1/session/login", json={"phone": num, "password": PW})
    assert r.status_code == 200 and r.json()["status"] == "code", r.text
    assert (await _me(cl))["verified"] is False          # kod girilmeden oturum yok
    r = await cl.post("/v1/phone/verify", json={"code": _code(cl.sms), "remember": False})
    assert r.status_code == 200 and r.json()["status"] == "login", r.text
    assert job in await _job_ids(cl)

    # iki asamali hesapta yalniz SMS koduyla giris kapali
    await _guest(cl)
    await cl.post("/v1/phone/start", json={"phone": num})
    assert (await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})).json()["status"] == "exists"
    assert (await cl.post("/v1/phone/switch", json={"merge": False})).status_code == 403


async def test_forgot_password_via_sms(client):
    cl = client
    num, _ = await _account(cl)
    await _guest(cl)
    await cl.post("/v1/phone/start", json={"phone": num})
    await cl.post("/v1/phone/verify", json={"code": _code(cl.sms)})
    r = await cl.post("/v1/phone/switch", json={"merge": False})
    assert r.status_code == 200 and r.json()["needs_password"] is False
    # SMS ile yeni girildi: eski sifre sorulmadan yenisi
    assert (await cl.post("/v1/me/password", json={"password": "yepyeni-sifre-7"})).status_code == 200
    await _guest(cl)
    r = await cl.post("/v1/session/login", json={"phone": num, "password": "yepyeni-sifre-7"})
    assert r.json()["status"] == "ok"


async def test_logout_others(client):
    cl = client
    num, _ = await _account(cl)
    first = cl.cookies.get("n3_oturum")
    await _guest(cl)
    await cl.post("/v1/session/login", json={"phone": num, "password": PW})
    assert (await _me(cl))["account"]["sessions"] >= 2
    r = await cl.post("/v1/session/logout-others")
    assert r.json()["closed"] >= 1
    assert (await _me(cl))["account"]["sessions"] == 1
    cl.cookies.set("n3_oturum", first)
    assert (await cl.get("/v1/me")).status_code == 401


async def test_device_list(client):
    cl = client
    num, _ = await _account(cl)
    await _guest(cl)
    cl.headers["user-agent"] = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Version/17.0 Mobile/15E148 Safari/604.1"
    await cl.post("/v1/session/login", json={"phone": num, "password": PW})
    d = (await cl.get("/v1/me/devices")).json()["devices"]
    assert len(d) >= 2 and d[0]["current"] and d[0]["device"] == "iPhone · Safari" and d[0]["remembered"] is False
    other = next(x for x in d if not x["current"])
    assert (await cl.post(f"/v1/me/devices/{other['id']}/logout")).status_code == 200
    assert len((await cl.get("/v1/me/devices")).json()["devices"]) == len(d) - 1
    del cl.headers["user-agent"]


def test_device_label():
    from app.auth import device_label
    assert device_label("Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36") == "Android · Chrome"
    assert device_label("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36 Edg/120") == "Windows · Edge"
    assert device_label(None) == "Bilinmeyen cihaz"
