"""Sohbet silme ve saklama suresi (034), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Silinen sohbetten kisisel icerik kalmaz; anonim ornek veri seti kutusuna duser ve uygulama onu okuyamaz.
"""
import secrets
import string

import psycopg
import pytest

from tests.test_flow_db import (  # noqa: F401  (fikstur ve atlama kurali)
    ADMIN,
    _guest,
    client,
    pytestmark,
)


def _marker() -> str:
    """Metinde temizlenmeden kalacak (yalniz harf) benzersiz sozcuk."""
    return "zq" + "".join(secrets.choice(string.ascii_lowercase) for _ in range(10))


def _q(sql: str, *args):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


def _owner_of(intent_id: str) -> str:
    return str(_q("SELECT owner_id FROM core.intents WHERE id = %s", intent_id)[0][0])


def _in_dataset(marker: str) -> list[str]:
    return [r[0] for r in _q(
        """SELECT sample::text FROM core.learning_inbox WHERE sample::text LIKE %s
           UNION ALL SELECT sample::text FROM core.learning_samples WHERE sample::text LIKE %s""",
        f"%{marker}%", f"%{marker}%")]


async def _job(cl, text: str) -> str:
    r = await cl.post("/v1/chat", json={"message": text})
    assert r.status_code == 200, r.text
    assert r.json()["intent_id"], r.text
    return r.json()["intent_id"]


async def test_erase_open_job_closes_and_leaves_only_anonymous_sample(client):
    cl = await _guest(client)
    m = _marker()
    intent_id = await _job(cl, f"Kombim arızalı {m} usta lazım. Adım Ahmet Yılmaz, numaram 0532 111 22 33")
    owner = _owner_of(intent_id)

    r = await cl.post(f"/v1/jobs/{intent_id}/erase", json={})
    assert r.status_code == 200, r.text
    assert r.json()["events"] > 0

    goal, cons, state, emb = _q("SELECT goal_summary, constraints, state, embedding FROM core.intents WHERE id = %s",
                                intent_id)[0]
    assert goal == "Silinmiş sohbet" and cons.get("erased") is True and "first_message" not in cons
    assert state not in ("active", "awaiting_user") and emb is None
    kinds = {k for (k,) in _q("SELECT kind FROM core.events WHERE intent_id = %s", intent_id)}
    assert "chat_message" not in kinds and "card_rendered" not in kinds
    assert "chat_erased" in kinds and "intent_closed" in kinds            # Sonuc ve makbuz kalir
    assert not _q("SELECT 1 FROM core.events WHERE owner_id = %s AND payload::text LIKE %s", owner, f"%{m}%")

    samples = _in_dataset(m)
    assert len(samples) == 1
    s = samples[0]
    for bad in ("Ahmet", "Yılmaz", "0532", owner, intent_id):
        assert bad not in s, bad

    # ikinci kez: degisiklik yok; acik olmayan is listede gorunmez
    r = await cl.post(f"/v1/jobs/{intent_id}/erase", json={})
    assert r.status_code == 200 and r.json()["events"] == 0
    assert intent_id not in str((await cl.get("/v1/jobs")).json())


async def test_app_role_cannot_read_dataset_or_delete_events(client):
    cl = await _guest(client)
    await _job(cl, "Evimi boyatmak istiyorum")
    from app.db.pool import owner_tx

    owner = _q("SELECT owner_id FROM core.intents ORDER BY created_at DESC LIMIT 1")[0][0]
    for table in ("core.learning_samples", "core.learning_inbox"):   # veri seti uygulamaya kapali
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with owner_tx(owner) as conn:
                await conn.execute(f"SELECT count(*) FROM {table}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        async with owner_tx(owner) as conn:
            await conn.execute("DELETE FROM core.events WHERE owner_id = %s", (owner,))


async def test_opt_out_and_erase_all(client):
    cl = await _guest(client)
    p = (await cl.get("/v1/me")).json()
    assert p["privacy"]["contribute"] is True and p["privacy"]["loose_days"] == 30
    assert any(b["id"] == "privacy" for b in p["screen"]["blocks"])

    m1 = _marker()
    closed_id = await _job(cl, f"Bahçe {m1} çim biçme hizmeti arıyorum")
    assert (await cl.post(f"/v1/jobs/{closed_id}/close", json={})).status_code == 200
    open_id = await _job(cl, "Evimi boyatmak istiyorum")
    owner = _owner_of(open_id)
    m2 = _marker()
    # ise baglanmamis sohbet: dogrudan olay olarak (model uydurmasina bagli kalmamak icin)
    _q("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
          VALUES (%s,'user','chat','inbound','chat_message', jsonb_build_object('text', %s::text))""",
       owner, f"bugün canım sıkkın {m2}")

    r = await cl.post("/v1/me/dataset", json={"contribute": False})
    assert r.status_code == 200 and (await cl.get("/v1/me")).json()["privacy"]["contribute"] is False

    r = await cl.post("/v1/me/chats/erase", json={})
    assert r.status_code == 200, r.text
    assert r.json()["jobs"] == 1 and r.json()["open_left"] == 1
    assert not _q("SELECT 1 FROM core.events WHERE owner_id = %s AND payload::text LIKE %s", owner, f"%{m2}%")
    assert _q("SELECT constraints ? 'erased' FROM core.intents WHERE id = %s", closed_id)[0][0] is True
    assert _q("SELECT constraints ? 'erased' FROM core.intents WHERE id = %s", open_id)[0][0] is False
    assert not _in_dataset(m1) and not _in_dataset(m2)       # katilmayayim dedi: ornek yok


async def test_retention_purges_expired_guest_and_flushes(client, monkeypatch):
    cl = await _guest(client)
    m = _marker()
    intent_id = await _job(cl, f"Laptop {m} tamiri lazım")
    owner = _owner_of(intent_id)
    # misafir oturumu 10 gun once bitmis gibi
    _q("""UPDATE core.auth_tokens SET created_at = now() - interval '41 days', expires_at = now() - interval '10 days'
           WHERE owner_id = %s AND token_type = 'session'""", owner)

    monkeypatch.setenv("N3_LEARNING_BATCH_MIN", "1")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.privacy import retention

    st = await retention.run()
    assert st["jobs"] >= 1 and st["flushed"] >= 1, st
    cons, state = _q("SELECT constraints, state FROM core.intents WHERE id = %s", intent_id)[0]
    assert cons.get("erased") is True and state == "expired"   # sistem kullanici adina sonuc beyan etmez
    assert not _q("SELECT 1 FROM core.events WHERE owner_id = %s AND kind = 'chat_message'", owner)
    assert not _q("SELECT 1 FROM core.learning_inbox")
    rows = _q("SELECT month, sample::text FROM core.learning_samples WHERE sample::text LIKE %s", f"%{m}%")
    assert len(rows) == 1 and rows[0][0].day == 1 and owner not in rows[0][1]
