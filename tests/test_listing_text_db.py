"""Ilan metni uctan uca (Anayasa 13.15): oneri, eksik bilgi, onay, yayindaki ilan, sonradan duzenleme. N3_TEST_ADMIN_URL gerekir."""
import json

import psycopg
import pytest

from app.agent import listing_text as lt
from app.llm import client as llm
from tests.test_booking_db import SETUP, _new_guest
from tests.test_edit_db import _cons, _job, _node, _open, _send
from tests.test_flow_db import ADMIN, client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")

ROOM = {"type": "single_select", "id": "oda", "label": "Oda sayısı", "options": [{"id": "uc", "label": "3+1"}, {"id": "iki", "label": "2+1"}]}
AREA = {"type": "number", "id": "brut_m2", "label": "Brüt alan", "min": 0, "unit": "m²"}


def _a(comp: dict, value: str, raw) -> dict:
    return {"id": comp["id"], "type": comp["type"], "label": comp["label"], "value": value, "raw": raw,
            "shared": True, "free_text": False, "comp": comp}


async def _home(cl) -> str:
    iid, _ = await _job(cl, [_a(ROOM, "3+1", "uc"), _a(AREA, "135 m²", 135)], phase="pick_providers", listed=False)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET kind = 'sell_asset', constraints = constraints || %s::jsonb WHERE id = %s", (json.dumps(
            {"type": "konut", "matrix": {"object": "daire", "action": "satmak"}, "facts": {},
             "place": {"city": "Samsun", "district": "Atakum", "by": "user"}}), iid))
    return iid


async def _t(cl, iid: str, status: int = 200, **body) -> dict:
    r = await cl.post(f"/v1/jobs/{iid}/text", json=body)
    assert r.status_code == status, r.text
    return r.json()


async def _view(cl, iid: str) -> dict:
    return (await cl.get(f"/v1/jobs/{iid}/match")).json()["visibility"]


def _calls(iid: str) -> int:
    with psycopg.connect(ADMIN) as c:
        return c.execute("SELECT count(*) FROM core.llm_calls WHERE intent_id = %s AND purpose = 'listing_text'", (iid,)).fetchone()[0]


async def test_suggestion_gap_approval_and_live_listing(client):  # noqa: F811
    iid = await _home(client)
    v = await _view(client, iid)
    assert v["text"]["state"] == "none" and v["text"]["want"] and "text" not in v["preview"]

    t = await _t(client, iid, op="suggest")
    assert t["state"] == "draft" and "3+1" in t["text"] and not t["want"] and len(t["gaps"]) == lt.MAX_GAPS
    assert all(g["type"] in ("single_select", "multi_select", "number") for g in t["gaps"])
    await _t(client, iid, op="suggest")
    assert _calls(iid) == 1                                            # ayni bilgi: model bir kez

    # onaysiz yayin: metin ilanda yok
    assert (await client.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})).status_code == 200
    lid = _cons(iid)["listing_id"]
    assert "text" not in _node(lid)

    gap = next(g for g in t["gaps"] if g["type"] == "single_select")
    await _t(client, iid, 422, op="answer", field=gap["id"], value="olmayan_secenek")
    await _t(client, iid, 409, op="answer", field="uydurma_alan", value="x")
    pick = gap["options"][0]
    t2 = await _t(client, iid, op="answer", field=gap["id"], value=pick["id"])
    assert {"label": gap["label"], "value": pick["label"]} in t2["preview"]["fields"] and t2["want"]
    assert gap["id"] not in [g["id"] for g in t2["gaps"]] and t2["gaps"]
    assert pick["label"] in [f["value"] for f in _node(lid)["fields"]]    # yayindaki ilan da guncel
    t3 = await _t(client, iid, op="suggest")
    assert all(x in t3["text"] for x in ("3+1", "135 m²", "Atakum", pick["label"]))      # metin butun bilgileri kullanir
    assert t3["search"]["description"].startswith("Satılık daire") and "Atakum" in t3["search"]["title"]
    skipped = t3["gaps"][0]["id"]
    t4 = await _t(client, iid, op="answer", field=skipped)
    assert skipped not in [g["id"] for g in t4["gaps"]] and not t4["want"]                # gecilen soru geri gelmez
    await _t(client, iid, 409, op="answer", field=skipped, value=1)

    await _t(client, iid, 409, op="use", text="Garantili, denize sıfır daire.")   # gorulmeyen metin onaylanamaz
    assert "text" not in _node(lid)
    on = await _t(client, iid, op="use", text=t3["text"])
    assert on["state"] == "on" and _node(lid)["text"] == t3["text"]
    page = await client.get(f"/is/{lid}", headers={"accept": "text/html"}, follow_redirects=True)
    assert f"<p>{t3['text']}</p>" in page.text and '<meta name="description" content="Satılık daire' in page.text

    # bilgi degisince ona dayanan cumle ilandan cikar
    card = await _open(client, iid)
    await _send(client, card, {**card["prefill"], "brut_m2": 140})
    assert "135" not in _node(lid).get("text", "") and pick["label"] in _node(lid)["text"]
    v = await _view(client, iid)
    assert v["text"]["redo"] and "çıkardım" in v["text"]["note"]
    again = await _t(client, iid, op="again")
    assert again["state"] == "draft" and "140 m²" in again["text"]
    assert pick["label"] in _node(lid)["text"]                          # yenisi onaylanana kadar onceki kalir

    await _t(client, iid, op="off")
    assert "text" not in _node(lid)
    assert (await _t(client, iid, op="on"))["want"]


async def test_own_text_and_its_limits(client):  # noqa: F811
    iid = await _home(client)
    r = await _t(client, iid, 422, op="write", text="Beni 0532 111 22 33 numarasından arayın lütfen")
    assert "telefon" in r["detail"]
    t = await _t(client, iid, op="write", text="Dairemi  kendim anlattım, 3.250.000 TL.")
    assert t["state"] == "on" and t["by"] == "user" and _calls(iid) == 0
    assert (await _view(client, iid))["preview"]["text"] == "Dairemi kendim anlattım, 3.250.000 TL."


async def test_invented_sentence_never_reaches_the_owner(client, monkeypatch):  # noqa: F811
    iid = await _home(client)

    async def lie(conn, **kw):
        assert "Dairemi" not in kw["user"] and "Evimi boyat" not in kw["user"]     # ilk cumle modele gitmez
        return {"cumleler": [{"metin": "Deniz manzaralı, asansörlü daire.", "kaynak": ["oda"]},
                             {"metin": "Satılık 3+1 daire.", "kaynak": ["oda"]}], "sor": ["uydurma"]}, None
    monkeypatch.setattr("app.agent.listing_text.call_json", lie)
    t = await _t(client, iid, op="suggest")
    assert t["text"] == "Satılık 3+1 daire." and len(t["gaps"]) == lt.MAX_GAPS


async def test_no_model_no_text_but_questions_stay(client, monkeypatch):  # noqa: F811
    iid = await _home(client)

    async def full(conn, **kw):
        raise llm.BudgetExceeded("doldu")
    monkeypatch.setattr("app.agent.listing_text.call_json", full)
    t = await _t(client, iid, op="suggest")
    assert t["state"] == "none" and t["text"] is None and len(t["gaps"]) == lt.MAX_GAPS and not t["want"]


async def test_sensitive_job_and_other_owner(client):  # noqa: F811
    iid = await _home(client)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.intents SET constraints = constraints || '{"sensitive_flag": true}' WHERE id = %s""", (iid,))
    assert (await _view(client, iid))["text"] is None
    await _t(client, iid, 409, op="suggest")
    assert _calls(iid) == 0
    await _new_guest(client)
    await _t(client, iid, 404, op="write", text="Başkasının ilanına yazı")


async def test_page_intro_comes_from_the_form_and_writes_nothing(client):  # noqa: F811
    await _new_guest(client)
    jid = (await client.post("/v1/chat", json={"message": "Berber dükkanım için randevu vereceğim"})).json()["intent_id"]
    r = await client.post(f"/v1/jobs/{jid}/booking/intro", json={"setup": {**SETUP, "business_name": "Ada Berber"}})
    assert r.status_code == 200, r.text
    x = r.json()
    assert x["text"] and "Ada Berber" in x["text"] and len(x["text"]) <= 300
    assert not (_cons(jid).get("booking") or {}).get("intro")
    assert (await client.post(f"/v1/jobs/{jid}/booking/intro", json={"setup": {}})).status_code == 422
