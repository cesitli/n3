"""Model cagrisi sirasinda veritabani baglantisi birakilir (app/db/pool.py: detached).

Calistirmak icin test_flow_db.py ile ayni ortam (N3_TEST_ADMIN_URL). Yoksa atlanir.
"""
import asyncio

import psycopg
import pytest

from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


class _Wrap:
    """Fake saglayici + model cevap verirken calisan bir kanca."""
    name, tier = "fake", 0

    def __init__(self, during):
        from app.llm.fake import FakeProvider
        self.fake, self.during, self.calls = FakeProvider(), during, 0

    async def complete_json(self, system, user, *, purpose):
        self.calls += 1
        await self.during(purpose)
        return await self.fake.complete_json(system, user, purpose=purpose)


async def test_connection_is_returned_to_pool_during_model_call(client, monkeypatch):  # noqa: F811
    """Havuzda tek baglanti varken model cagrisi sirasinda baska bir islem acilabilmeli (eskiden kilitlenirdi)."""
    from app.config import get_settings
    from app.db import pool
    from app.llm import client as llm

    await pool.close_pool()
    monkeypatch.setenv("N3_DB_POOL_MIN", "1")
    monkeypatch.setenv("N3_DB_POOL_MAX", "1")
    get_settings.cache_clear()
    seen = []

    async def other_request(_):
        async with pool.anon_tx() as c:   # ayni anda baska bir istek
            seen.append((await (await c.execute("SELECT 1 AS x")).fetchone())["x"])

    prov = _Wrap(lambda p: asyncio.wait_for(other_request(p), timeout=5))
    llm.set_provider(prov)
    try:
        cl = await _guest(client)
        r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})
        assert r.status_code == 200, r.text
        assert prov.calls >= 1 and seen and all(x == 1 for x in seen)
        assert r.json()["intent_id"]
    finally:
        llm.set_provider(None)


async def test_intent_changed_during_model_call_is_not_overwritten(client):  # noqa: F811
    from app.llm import client as llm

    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})
    assert r.status_code == 200, r.text
    iid = r.json()["intent_id"]
    with psycopg.connect(ADMIN) as c:
        owner = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]

    async def concurrent_edit(purpose):
        # Ikinci sekme ayni isi degistirdi (baglanti birakilmisken)
        from app.db.pool import owner_tx
        async with owner_tx(owner) as c:
            await c.execute("UPDATE core.intents SET goal_summary = 'ikinci sekme' WHERE id = %s", (iid,))

    llm.set_provider(_Wrap(concurrent_edit))
    try:
        r = await cl.post("/v1/chat", json={"message": "Kadıköy'de, yarın gelsin", "intent_id": iid})
    finally:
        llm.set_provider(None)
    assert r.status_code == 409, r.text
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT goal_summary FROM core.intents WHERE id = %s", (iid,)).fetchone()[0] == "ikinci sekme"
    # Sonraki istek guncel isle normal surer
    r = await cl.post("/v1/chat", json={"message": "Kadıköy'de, yarın gelsin", "intent_id": iid})
    assert r.status_code == 200, r.text


async def test_budget_exceeded_still_rolls_back_whole_turn(client, monkeypatch):  # noqa: F811
    """Hak denetimi baglanti birakilmadan once yapilir: hak dolunca tur eskisi gibi modelsiz yeniden kurulur."""
    from app.config import get_settings

    monkeypatch.setenv("N3_GUEST_DAILY_LLM_CALLS", "1")
    get_settings.cache_clear()
    cl = await _guest(client)
    assert (await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})).status_code == 200
    r = await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum", "new": True})
    assert r.status_code == 200, r.text
    assert "hak" in (r.json()["notice"] or "") + (r.json()["reply"] or "")
