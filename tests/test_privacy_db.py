"""Sohbet silme ve saklama suresi (034, 085), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Islem sohbetten bagimsizdir: sohbet silinince is, ilan ve teklifler durur (085).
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


async def test_erase_draft_chat_leaves_only_anonymous_sample(client):
    """Henuz is dogmamis taslak yalniz sohbettir: sohbetiyle birlikte gider."""
    cl = await _guest(client)
    m = _marker()
    intent_id = await _job(cl, f"Kombim arızalı {m} usta lazım. Adım Ahmet Yılmaz, numaram 0532 111 22 33")
    owner = _owner_of(intent_id)

    r = await cl.post(f"/v1/jobs/{intent_id}/erase", json={})
    assert r.status_code == 200, r.text
    assert r.json()["events"] > 0 and r.json()["kept"] is False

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


def _publish(intent_id: str, owner: str, token: str) -> tuple[str, str]:
    """Isi yayindaymis ve bir teklif gelmis duruma getirir (kart akisi baska testlerde)."""
    lid = str(_q("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
                    VALUES (%s,'listing','Boya badana','public','active','user',
                            jsonb_build_object('topic','boya','expires_at', now() + interval '10 days')) RETURNING id""", owner)[0][0])
    _q("""UPDATE core.intents SET phase = 'awaiting_quotes', state = 'awaiting_external',
            constraints = (constraints - 'current_card_id') || jsonb_build_object('listing_id', %s::text, 'said', '["ham cumle"]'::jsonb)
           WHERE id = %s""", lid, intent_id)
    _q("""INSERT INTO core.auth_tokens (owner_id, intent_id, token_hash, token_type, scopes, meta, expires_at)
          VALUES (%s,%s,sha256(%s::bytea),'magic_link','{submit_quote}','{}', now() + interval '5 days')""",
       owner, intent_id, token.encode())
    qid = str(_q("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                    VALUES (%s,%s,'provider','magic_link','inbound','quote_submitted',
                            '{"answers":{"price":{"value":12500},"when":{"value":"this_week"}}}') RETURNING id""", owner, intent_id)[0][0])
    return lid, qid


async def test_erase_chat_keeps_job_listing_and_quotes(client):
    """085: sohbet silinir; is acik kalir, ilan yayinda, teklif ve baglanti duruyor, is sonuclanabiliyor."""
    cl = await _guest(client)
    m = _marker()
    intent_id = await _job(cl, f"Evimi boyatmak istiyorum {m}")
    owner = _owner_of(intent_id)
    token = secrets.token_urlsafe(16)
    lid, qid = _publish(intent_id, owner, token)
    before = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert before["work"] is True and before["talk_erased"] is False

    r = await cl.post(f"/v1/jobs/{intent_id}/erase", json={})
    assert r.status_code == 200, r.text
    assert r.json()["kept"] is True and r.json()["events"] > 0

    # konusma gitti
    kinds = {k for (k,) in _q("SELECT kind FROM core.events WHERE intent_id = %s", intent_id)}
    assert kinds.isdisjoint({"chat_message", "chat_reply", "card_rendered", "card_answered"})
    assert {"quote_submitted", "chat_erased"} <= kinds
    cons = _q("SELECT constraints FROM core.intents WHERE id = %s", intent_id)[0][0]
    assert "said" not in cons and "erased" not in cons
    tl = (await cl.get(f"/v1/jobs/{intent_id}/timeline")).json()["items"]
    assert tl and all(x["who"] == "trace" for x in tl) and "Yeni teklif geldi" in [x["text"] for x in tl]

    # islem duruyor
    d = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert d["talk_erased"] is True
    for k in ("title", "phase", "status", "quotes", "links", "listed", "plan"):
        assert d[k] == before[k], k
    assert intent_id in [j["intent_id"] for j in (await cl.get("/v1/jobs")).json()["jobs"]]
    assert _q("SELECT status, visibility FROM core.nodes WHERE id = %s", lid)[0] == ("active", "public")
    assert _q("SELECT revoked_at FROM core.auth_tokens WHERE intent_id = %s AND token_type = 'magic_link'", intent_id) == [(None,)]
    assert {x["kind"] for x in (await cl.get(f"/v1/jobs/{intent_id}/outputs")).json()["items"]} == {"quote", "listing", "link"}

    # ornek bir kez alinir; ikinci silme bir sey degistirmez
    assert len(_in_dataset(m)) == 1
    r = await cl.post(f"/v1/jobs/{intent_id}/erase", json={})
    assert r.json() == {"ok": True, "events": 0, "kept": True}

    # suren isin kaydi silinemez; is sonuclaninca kayit (sonuc, teklif) sohbetsiz de durur
    assert (await cl.post(f"/v1/jobs/{intent_id}/erase-record", json={})).status_code == 409
    card = (await cl.get(f"/v1/jobs/{intent_id}/outcome")).json()["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {"outcome": {"value": "agreed_offline"}}})
    assert r.status_code == 200, r.text
    day = _q("""UPDATE core.intents SET result = result || jsonb_build_object('at', now() - interval '20 days')
                 WHERE id = %s RETURNING result ->> 'at'""", intent_id)[0][0][:10]
    assert (await cl.post(f"/v1/jobs/{intent_id}/erase", json={})).json()["kept"] is True
    done = (await cl.get("/v1/jobs")).json()["done"]
    assert [(x["intent_id"], x["at"][:10]) for x in done] == [(intent_id, day)]   # kapanis tarihi degismez
    assert _q("SELECT 1 FROM core.events WHERE id = %s", qid)

    # kaydi silmek kullanicinin ayri istegi
    assert (await cl.post(f"/v1/jobs/{intent_id}/erase-record", json={})).status_code == 200
    assert (await cl.get(f"/v1/jobs/{intent_id}")).status_code == 404
    assert not _q("SELECT 1 FROM core.events WHERE id = %s", qid)
    assert len(_in_dataset(m)) == 1


async def test_erase_chat_keeps_pending_question(client):
    """Isin bekleyen sorusu isin parcasidir: sohbet silinse de cevaplanabilir."""
    cl = await _guest(client)
    intent_id = await _job(cl, "Evimi boyatmak istiyorum")
    _q("""UPDATE core.intents SET constraints = constraints || '{"on_payment":{}}' WHERE id = %s""", intent_id)   # kayit dogmus
    card = (await cl.get(f"/v1/jobs/{intent_id}")).json()["card"]
    assert card
    assert (await cl.post(f"/v1/jobs/{intent_id}/erase", json={})).json()["kept"] is True
    d = (await cl.get(f"/v1/jobs/{intent_id}")).json()
    assert d["card"]["card_id"] == card["card_id"] and d["card_stale"] is False
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "skip", "answers": {}})
    assert r.status_code == 200, r.text


async def test_erase_is_owner_only(client):
    cl = await _guest(client)
    intent_id = await _job(cl, "Evimi boyatmak istiyorum")
    _publish(intent_id, _owner_of(intent_id), secrets.token_urlsafe(16))
    cl.cookies.clear()
    await _guest(cl)
    for path in ("erase", "erase-record"):
        assert (await cl.post(f"/v1/jobs/{intent_id}/{path}", json={})).status_code == 404
    assert _q("SELECT 1 FROM core.events WHERE intent_id = %s AND kind = 'chat_message'", intent_id)


async def test_erase_all_keeps_every_job(client):
    cl = await _guest(client)
    m = _marker()
    work = await _job(cl, f"Evimi boyatmak istiyorum {m}")
    owner = _owner_of(work)
    lid, _ = _publish(work, owner, secrets.token_urlsafe(16))
    r = await cl.post("/v1/me/chats/erase", json={})
    assert r.status_code == 200, r.text
    assert (r.json()["kept"], r.json()["jobs"], r.json()["open_left"]) == (1, 0, 0)
    assert not _q("SELECT 1 FROM core.events WHERE owner_id = %s AND kind IN ('chat_message','chat_reply')", owner)
    d = (await cl.get(f"/v1/jobs/{work}")).json()
    assert d["phase"] == "awaiting_quotes" and d["quotes"] == 1 and d["listed"] is True
    assert _q("SELECT status FROM core.nodes WHERE id = %s", lid)[0][0] == "active"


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


async def test_retention_keeps_member_jobs_and_drops_their_talk(client):
    """089: suresi dolan isin yalniz sohbeti gider; is, ilan ve teklif durur. Is dogmamis taslak tumuyle gider."""
    cl = await _guest(client)
    m = _marker()
    work = await _job(cl, f"Evimi boyatmak istiyorum {m}")
    owner = _owner_of(work)
    lid, qid = _publish(work, owner, secrets.token_urlsafe(16))
    draft = await _job(cl, "Laptop tamiri lazım")
    assert _owner_of(draft) == owner and draft != work
    fresh = await _job(cl, "Nakliyeci arıyorum")
    _q("""UPDATE core.nodes SET attributes = attributes - 'guest' WHERE id = %s""", owner)      # uye
    _q("""UPDATE core.intents SET state = CASE WHEN id = %s THEN 'closed' ELSE 'cancelled' END,
                 closed_at = now() - interval '1096 days' WHERE id = ANY(%s::uuid[])""", work, [work, draft])
    goal, cons = _q("SELECT goal_summary, constraints FROM core.intents WHERE id = %s", work)[0]

    from app.privacy import retention

    st = await retention.run()
    assert st["talks"] >= 1 and st["jobs"] >= 1 and st["errors"] == 0, st
    after = _q("SELECT goal_summary, constraints FROM core.intents WHERE id = %s", work)[0]
    assert after[0] == goal and after[1].get("first_message") == cons.get("first_message") and "erased" not in after[1]
    assert _q("SELECT name <> 'Silinmiş kayıt', visibility FROM core.nodes WHERE id = %s", lid)[0] == (True, "public")
    assert _q("SELECT 1 FROM core.events WHERE id = %s", qid)
    assert not _q("SELECT 1 FROM core.events WHERE intent_id = %s AND kind IN ('chat_message','chat_reply')", work)
    assert _q("SELECT actor_kind FROM core.events WHERE intent_id = %s AND kind = 'chat_erased'", work) == [("system",)]
    assert _q("SELECT constraints ->> 'erased' FROM core.intents WHERE id = %s", draft)[0][0] == "true"
    assert _q("SELECT 1 FROM core.events WHERE intent_id = %s AND kind = 'chat_message'", fresh)     # suresi dolmadi

    # konusmasi silinmis is her gece yeniden gelmez
    due = "SELECT intent_id::text FROM core.retention_due('30 days', '1095 days', '7 days', 5000)"
    assert work not in [i for (i,) in _q(due)]


async def test_ogrenme_silinmeyi_beklemez(client, monkeypatch):
    """126: biten is ve durmus sohbet ayni gece girer, kisisel bilgi girmez, ikinci kez alinmaz, asli yerinde durur."""
    from app.config import get_settings
    from app.privacy import retention

    monkeypatch.setenv("N3_LEARNING_BATCH_MIN", "1")
    get_settings.cache_clear()
    cl, m = await _guest(client), _marker()
    iid = await _job(cl, f"Laptop {m} tamiri lazım, adım Zeynep, numaram 0532 111 22 33")
    owner = _owner_of(iid)
    _q("UPDATE core.intents SET state = 'closed', phase = 'done', closed_at = now() WHERE id = %s", iid)
    say = "SELECT sample::text FROM core.learning_samples WHERE sample::text LIKE %s"

    await retention.run()
    assert not _q(say, f"%{m}%")                 # eski aydinlatma metnini okuyan: yalniz silinirken
    _q("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
          VALUES (%s, 'user', 'app', 'inbound', 'privacy_notice_ack', '{"notice_version": "v5"}')""", owner)
    _q("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, created_at)
          VALUES (%s, 'user', 'chat', 'inbound', 'chat_message', %s, now() - interval '3 hours')""", owner, '{"text": "sohbet %s"}' % m)
    assert (await retention.run())["learned"] == 2
    rows = [r[0] for r in _q(say, f"%{m}%")]
    assert len(rows) == 2 and not any(x in r for r in rows for x in ("Zeynep", "0532", owner, iid))
    assert _q("SELECT 1 FROM core.events WHERE intent_id = %s AND kind = 'chat_message'", iid)      # konusma durur
    assert (await retention.run())["learned"] == 0

    r = await cl.post(f"/v1/jobs/{iid}/erase", json={})
    assert r.status_code == 200, r.text
    await retention.run()
    assert len(_q(say, f"%{m}%")) == 2           # silinirken ikinci kez girmedi


async def test_ogrenmeye_katilmayanin_ornegi_alinmaz(client, monkeypatch):
    from app.config import get_settings
    from app.privacy import retention

    monkeypatch.setenv("N3_LEARNING_BATCH_MIN", "1")
    get_settings.cache_clear()
    cl, m = await _guest(client), _marker()
    iid = await _job(cl, f"Laptop {m} tamiri lazım")
    _q("UPDATE core.intents SET state = 'closed', phase = 'done', closed_at = now() WHERE id = %s", iid)
    _q("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
          VALUES (%s, 'user', 'app', 'inbound', 'privacy_notice_ack', '{"notice_version": "v5"}')""", _owner_of(iid))
    assert (await cl.post("/v1/me/dataset", json={"contribute": False})).status_code == 200
    await retention.run()
    assert not _q("SELECT 1 FROM core.learning_samples WHERE sample::text LIKE %s", f"%{m}%")
