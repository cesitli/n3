"""Paylasimli hiz siniri (053) ve gunluk SMS tavani. Ortam: tests/test_flow_db.py ile ayni; yoksa atlanir."""
import secrets

import pytest

from tests.test_flow_db import ADMIN  # noqa: F401
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_phone_db import _guest, _phone, client  # noqa: F401  (fikstur)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


async def test_shared_counter_holds_across_workers(client, monkeypatch):  # noqa: F811
    from app import ratelimit
    from app.config import get_settings

    key = secrets.token_hex(8)
    monkeypatch.setenv("N3_RATE_BACKEND", "memory")
    get_settings.cache_clear()
    assert [await ratelimit.allow("t_mem", key, 2) for _ in range(3)] == [True, True, False]
    ratelimit.reset()   # baska bir isci: kendi sayaci bos
    assert await ratelimit.allow("t_mem", key, 2) is True   # surec ici sayac isciler arasinda paylasilmaz

    monkeypatch.setenv("N3_RATE_BACKEND", "db")
    get_settings.cache_clear()
    assert [await ratelimit.allow("t_db", key, 2) for _ in range(2)] == [True, True]
    ratelimit.reset()   # baska bir isci
    assert await ratelimit.allow("t_db", key, 2) is False   # sayac veritabaninda: sinir gevsemez
    assert await ratelimit.allow("t_db", secrets.token_hex(8), 2) is True   # baska anahtar etkilenmez
    assert await ratelimit.allow("t_db", key, 0) is True   # 0 = sinirsiz


async def test_shared_counter_keeps_no_plain_keys(client, monkeypatch):  # noqa: F811
    import psycopg

    from app import ratelimit
    from app.config import get_settings

    monkeypatch.setenv("N3_RATE_BACKEND", "db")
    get_settings.cache_clear()
    ip = "203.0.113.77"
    assert await ratelimit.allow("t_plain", ip, 5)
    with psycopg.connect(ADMIN) as c:
        rows = c.execute("SELECT key_hash FROM core.rate_hits WHERE bucket = 't_plain'").fetchall()
        assert rows and all(ip.encode() not in bytes(r[0]) for r in rows)
        # uygulama rolu tabloyu dogrudan okuyamaz
        assert not c.execute("SELECT has_table_privilege('n3_app', 'core.rate_hits', 'SELECT')").fetchone()[0]


async def test_daily_sms_cap_stops_sending(client, monkeypatch):  # noqa: F811
    from app import ratelimit
    from app.config import get_settings

    monkeypatch.setenv("N3_SMS_DAILY_MAX", "1")
    get_settings.cache_clear()
    ratelimit.reset()
    cl = client
    await _guest(cl)
    assert (await cl.post("/v1/phone/start", json={"phone": _phone()})).status_code == 200
    sent = len(cl.sms.sent)
    await _guest(cl)   # baska bir misafir, baska numara
    r = await cl.post("/v1/phone/start", json={"phone": _phone()})
    assert r.status_code == 503, r.text
    assert len(cl.sms.sent) == sent   # kod gitmedi
