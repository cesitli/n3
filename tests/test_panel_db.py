"""Panelim bir bolumu yuzunden bosalmaz (uctan uca, PostgreSQL). Ortam: tests/test_flow_db.py ile ayni.

Sunucuda yeni bir migration (ornegin 055 kredi, 056 sonuc onayi) henuz kurulmamisken /v1/me 500 donuyor ve
Panelim bos kaliyordu. Artik her bolum ayri okunur: hata veren bolum gorunmez, gerisi gelir ve panel bunu soyler.
Burada iki bolumu, kurulmamis migration'in verdigi hatalarla bozup panelin yine geldigini sinariz.
"""
import re
import secrets

import pytest
from psycopg import errors

from tests.test_flow_db import ADMIN, client  # noqa: F401  (ayni fikstur)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


async def _guest(cl):
    cl.cookies.clear()
    r = await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    assert r.status_code == 200, r.text


async def _verified(cl, monkeypatch):
    from app.config import get_settings
    from app.sms import set_sms_provider
    from app.sms.console import ConsoleSms

    monkeypatch.setenv("N3_SMS_PROVIDER", "console")
    get_settings.cache_clear()
    sms = ConsoleSms()
    set_sms_provider(sms)
    await _guest(cl)
    num = "05" + "".join(str(secrets.randbelow(10)) for _ in range(9))
    assert (await cl.post("/v1/phone/start", json={"phone": num})).status_code == 200
    code = re.search(r"kodunuz: (\d{6})", sms.sent[-1][1]).group(1)
    assert (await cl.post("/v1/phone/verify", json={"code": code})).status_code == 200
    set_sms_provider(None)


async def test_panel_whole(client):  # noqa: F811
    await _guest(client)
    r = await client.get("/v1/me")
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["unavailable"] == []
    assert not any(b["id"] == "unavailable" for b in me["screen"]["blocks"])


async def test_panel_survives_broken_sections(client, monkeypatch):  # noqa: F811
    from app import credit, results

    async def no_056(conn, limit=20):   # 056 kurulmamis: results._q bunu 503'e cevirir
        await results._q(conn, "SELECT * FROM core.yok_boyle_fonksiyon(%s)", (limit,))

    async def no_055(conn):             # 055 kurulmamis: credit._err ham hatayi yukari atar
        raise errors.UndefinedFunction("function core.credit_balance() does not exist")

    async def other(conn, limit=20):    # beklenmeyen herhangi bir hata da paneli bosaltmaz
        raise RuntimeError("beklenmeyen")

    await _verified(client, monkeypatch)
    for pending in (no_056, other):
        monkeypatch.setattr(results, "pending", pending)
        monkeypatch.setattr(credit, "summary", no_055)
        r = await client.get("/v1/me")
        assert r.status_code == 200, r.text
        me = r.json()
        assert set(me["unavailable"]) == {"results", "credit"}
        ids = [b["id"] for b in me["screen"]["blocks"]]
        # bozuk bolumler yok, gerisi var; panel eksik oldugunu soyler
        assert "results_pending" not in ids and "credit" not in ids
        assert {"head", "unavailable", "roles", "usage", "profile", "account"} <= set(ids)
        assert me["level"] == "Doğrulanmış" and me["roles"]


async def test_tools_for_rail(client, monkeypatch):  # noqa: F811
    """Sol kenardaki Araclar (/v1/me/tools): verisi olmayan hesapta bos; bozuk bir arac ozeti listeyi dusurmez."""
    from app import stock

    await _guest(client)
    r = await client.get("/v1/me/tools")
    assert r.status_code == 200, r.text
    assert r.json() == {"tools": []}

    async def broken(conn, owner_id):
        raise RuntimeError("beklenmeyen")

    monkeypatch.setattr(stock, "summary", broken)
    r = await client.get("/v1/me/tools")
    assert r.status_code == 200 and r.json() == {"tools": []}
