"""Yayindaki isin bilgilerini duzenleme (app/agent/edit.py). N3_TEST_ADMIN_URL gerekir."""
from __future__ import annotations

import json
import os

import httpx
import psycopg
import pytest

from tests.test_flow_db import client  # noqa: F401  (ortak fikstur)

ADMIN = os.environ.get("N3_TEST_ADMIN_URL")
pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")

ROOMS = {"type": "single_select", "id": "oda", "label": "Kaç oda?", "allow_other": True,
         "options": [{"id": "iki", "label": "2 oda"}, {"id": "uc", "label": "3 oda"}]}
AREA = {"type": "number", "id": "alan", "label": "Kaç m²?", "min": 1, "max": 1000, "unit": "m²"}
NOTE = {"type": "text", "id": "not_", "label": "Eklemek istediğin?"}


def _a(comp: dict, value: str, raw, **kw) -> dict:
    return {"id": comp["id"], "type": comp["type"], "label": comp["label"], "value": value, "raw": raw,
            "shared": comp["type"] != "text", "free_text": comp["type"] == "text", "comp": comp, **kw}


ANSWERS = [_a(ROOMS, "2 oda", "iki"), _a(AREA, "90 m²", 90), _a(NOTE, "Acele", "Acele")]


async def _job(cl, answers=ANSWERS, phase="awaiting_quotes", listed=True) -> tuple[str, str | None]:
    """Ozeti onaylanmis, yayindaki is."""
    r = await cl.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
    assert r.status_code == 200, r.text
    iid = (await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.intents SET phase = %s, state = 'awaiting_external',
                            constraints = (constraints - 'current_card_id') || %s::jsonb WHERE id = %s""",
                  (phase, json.dumps({"answers": answers, "facts": {"oda": "2 oda", "renk": "beyaz"}}), iid))
    if not listed:
        return iid, None
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return iid, _cons(iid)["listing_id"]


def _cons(iid: str) -> dict:
    with psycopg.connect(ADMIN) as c:
        return c.execute("SELECT constraints FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]


def _node(lid: str) -> dict:
    with psycopg.connect(ADMIN) as c:
        return c.execute("SELECT attributes FROM core.nodes WHERE id = %s", (lid,)).fetchone()[0]


async def _open(cl, iid: str) -> dict:
    r = await cl.post(f"/v1/jobs/{iid}/edit", json={})
    assert r.status_code == 200, r.text
    return r.json()["card"]


async def _send(cl, card: dict, answers: dict, action: str = "submit") -> dict:
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": action,
                                                "answers": {k: v if isinstance(v, dict) and "state" in v else {"value": v}
                                                            for k, v in answers.items()}})
    assert r.status_code == 200, r.text
    return r.json()


async def test_edit_updates_job_and_live_listing(client):
    iid, lid = await _job(client)
    before = _node(lid)
    assert (await client.get(f"/v1/jobs/{iid}")).json()["editable"] is True
    card = await _open(client, iid)
    assert card["prefill"] == {"oda": "iki", "alan": 90, "not_": "Acele"}

    r = await _send(client, card, {"oda": "uc", "alan": 90, "not_": "Acele"})
    assert r["card"] is None and r["result"] == {"edited": True, "listed": True}
    assert "Kaç oda." in r["reply"] and "Kaç m²" not in r["reply"] and "güncellendi" in r["reply"]
    c, after = _cons(iid), _node(lid)
    assert [a["value"] for a in c["answers"]] == ["3 oda", "90 m²", "Acele"]
    assert "edit" not in c and c["listing_id"] == lid
    assert c["facts"] == {"renk": "beyaz"}   # cumleden cikarilan eski bilgi yeni cevapla celismez
    assert [f["value"] for f in after["fields"]] == ["3 oda", "90 m²"]
    assert after["expires_at"] == before["expires_at"]
    d = (await client.get(f"/v1/jobs/{iid}")).json()
    assert d["phase"] == "awaiting_quotes" and d["listed"]
    # ayni kart ikinci kez gonderilemez
    assert (await client.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {}})).status_code == 409


async def test_opening_the_form_leaves_no_trace_in_the_chat(client):
    iid, _ = await _job(client)
    await _open(client, iid)
    tl = (await client.get(f"/v1/jobs/{iid}/timeline")).json()["items"]
    assert all(x["text"] != "Bilgilerini düzenle" for x in tl)
    r = await _send(client, await _open(client, iid), {"oda": "iki", "alan": 90, "not_": "Acele"})
    assert r["result"] == {"edited": False, "listed": False} and "değiştirmedin" in r["reply"]


async def test_cleared_and_own_answers(client):
    iid, lid = await _job(client)
    card = await _open(client, iid)
    r = await _send(client, card, {"oda": {"state": "other", "value": None, "other_text": "Stüdyo"}, "alan": 90})
    assert "yalnız sende kalır" in r["reply"]
    c = _cons(iid)
    assert [a["id"] for a in c["answers"]] == ["oda", "alan"]   # silinen not gitti
    assert [f["value"] for f in _node(lid)["fields"]] == ["90 m²"]
    # kendi yazdigi cevap sonraki duzenlemede secili gelir; dokunulmazsa degismez ve paylasilmaz
    card = await _open(client, iid)
    assert card["prefill"]["oda"] == "kendi_cevabin"
    await _send(client, card, {"oda": "kendi_cevabin", "alan": 95})
    a = _cons(iid)["answers"][0]
    assert a["value"] == "Diğer: Stüdyo" and a["shared"] is False
    await _send(client, await _open(client, iid), {"oda": "uc", "alan": 95})
    a = _cons(iid)["answers"][0]
    assert a["shared"] and [o["id"] for o in a["comp"]["options"]] == ["iki", "uc"]


async def test_many_answers_come_in_pages(client):
    many = [_a({**AREA, "id": f"s{i}", "label": f"Soru {i}?"}, f"{i} m²", i) for i in range(1, 8)]
    iid, lid = await _job(client, many)
    card = await _open(client, iid)
    assert len(card["components"]) == 5 and [a["kind"] for a in card["actions"]] == ["submit", "skip"]
    r = await _send(client, card, {"s1": 100}, "skip")   # gecilen sayfada bir sey kaydedilmez
    assert r["reply"] is None and [c["id"] for c in r["card"]["components"]] == ["s6", "s7"]
    r = await _send(client, r["card"], {"s6": 60, "s7": 7})
    assert r["card"] is None and "Soru 6." in r["reply"]
    assert [f["value"] for f in _node(lid)["fields"]] == ["1 m²", "2 m²", "3 m²", "4 m²", "5 m²", "60 m²", "7 m²"]


async def test_old_job_uses_its_own_cards(client):
    """Sorusu cevapla saklanmamis (onceki surumden) is: soru isin kartindan bulunur."""
    old = [{k: v for k, v in a.items() if k != "comp"} for a in ANSWERS[:1]]
    iid, _ = await _job(client, old)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                     SELECT owner_id, id, 'system', 'app', 'internal', 'card_rendered', %s::jsonb FROM core.intents WHERE id = %s""",
                  (json.dumps({"card_id": "x", "title": "t", "components": [ROOMS]}), iid))
    card = await _open(client, iid)
    assert card["prefill"] == {"oda": "iki"} and card["components"][0]["label"] == "Kaç oda?"


async def test_open_quote_link_shows_new_details(client):
    iid, _ = await _job(client)
    r = await client.post(f"/v1/intents/{iid}/providers",
                          json={"contacts": [{"name": "Ali Usta", "phone": "05321112233"}]})
    assert r.status_code == 200, r.text
    await _send(client, await _open(client, iid), {"oda": "uc", "alan": 90, "not_": "Acele"})
    with psycopg.connect(ADMIN) as c:
        meta = c.execute("SELECT meta FROM core.auth_tokens WHERE intent_id = %s AND token_type = 'magic_link'",
                         (iid,)).fetchone()[0]
    comps = {x["id"]: x for x in meta["card"]["components"]}
    assert "3 oda" in comps["job"]["text"] and len(comps) > 1


async def test_not_editable(client):
    iid, _ = await _job(client, phase="fulfil", listed=False)
    assert (await client.get(f"/v1/jobs/{iid}")).json()["editable"] is False
    r = await client.post(f"/v1/jobs/{iid}/edit", json={})
    assert r.status_code == 409 and "teklifle ilerliyorsun" in r.json()["detail"]


async def test_only_the_owner_can_edit(client):
    from app.main import app

    iid, _ = await _job(client)
    card = await _open(client, iid)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as other:
        await other.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": "v1"})
        assert (await other.post(f"/v1/jobs/{iid}/edit", json={})).status_code == 404
        assert (await other.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {}})).status_code == 404


async def test_edit_wish_in_the_chat_opens_the_form(client):
    iid, _ = await _job(client)
    r = (await client.post("/v1/chat", json={"message": "Talebimi düzenlemek istiyorum", "intent_id": iid})).json()
    assert r["resume"]["intent_id"] == iid and r["resume"]["edit"] is True
    tl = (await client.get(f"/v1/jobs/{iid}/timeline")).json()["items"]
    assert tl[-1]["text"] == r["reply"] and tl[-2]["text"] == "Talebimi düzenlemek istiyorum"
