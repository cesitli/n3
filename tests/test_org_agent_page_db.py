"""Kurumun vekili sayfada cevaplar (048), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Is acik degilse sayfada kutu yok ve uc 404. Acikken: konular sayfadakiler kadar, cevap yalniz sayfadan, hassas
konu ve pazarlikta yonlendirme. Ziyaretcinin sorusu saklanmaz; kayda konu ve sonuc vekilin kimligiyle gecer.
"""
import psycopg

from tests.test_auth_db import _account
from tests.test_flow_db import ADMIN
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_org_agent_db import SHOP
from tests.test_org_branches_db import _page
from tests.test_orgs_db import _jar, _use
from tests.test_phone_db import (
    client,  # noqa: F401,F811
    pytestmark,  # noqa: F401
)


async def test_agent_answers_on_page(client):
    cl = client
    await _account(cl)
    org = (await cl.post("/v1/orgs", json={"type": "limited", "name": "Sayfa Vekil Ltd"})).json()["org"]["id"]
    assert (await cl.post(f"/v1/orgs/{org}/act")).status_code == 200
    _, lid = await _page(cl, {**SHOP, "capabilities": ["booking", "order", "quote"]})
    owner = _jar(cl)
    base = ["gelenler", "karar_onerisi", "taslak"]
    assert (await cl.put("/v1/org/agent", json={"name": "Sayfa asistanı", "skills": base})).status_code == 200

    # Is verilmemis: sayfada kutu yok, uc kapali
    _use(cl, {})
    x = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert "agent" not in x["business"] and all(b["type"] != "ask" for b in x["screen"]["blocks"])
    assert (await cl.post(f"/v1/listings/{lid}/ask", json={"topic": "price"})).status_code == 404

    _use(cl, owner)
    r = await cl.put("/v1/org/agent", json={"name": "Sayfa asistanı", "skills": base + ["sayfada_cevap"]})
    assert r.status_code == 200, r.text
    agent_id = r.json()["id"]
    v = (await cl.get("/v1/org/agent")).json()
    assert v["page"] == {"answered": 0, "redirect": 0, "unknown": 0}

    _use(cl, {})
    x = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    ask = next(b for b in x["screen"]["blocks"] if b["type"] == "ask")
    assert ask["agent"] == "Sayfa asistanı" and [b["id"] for b in x["screen"]["blocks"]][:2] == ["contact", "ask"]
    assert [t["key"] for t in ask["topics"]] == ["price", "hours", "where", "booking", "order"]

    async def q(**body):
        r = await cl.post(f"/v1/listings/{lid}/ask", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    a = await q(topic="price")
    assert a["agent"] == "Sayfa asistanı" and "Saç kesimi 450 TL" in a["text"] and "Şampuan 120 TL" in a["text"]
    a = await q(topic="hours")
    assert "08:00–22:00" in a["text"]
    a = await q(topic="order")
    assert a["next"] == "order"
    a = await q(question="Saç kesimi kaç para?")
    assert a["text"].startswith("Saç kesimi: 450 TL") and a["next"] == "booking"
    a = await q(question="Kapora alıyor musunuz? 0532 999 88 77")
    assert a["outcome"] == "redirect" and a["next"] == "message" and "0532" not in a["text"]
    a = await q(question="Saç kesiminde indirim yapar mısınız")
    assert a["outcome"] == "redirect" and "pazarlık" in a["text"]
    a = await q(question="Kediniz var mı")
    assert a["outcome"] == "unknown"
    assert (await cl.post(f"/v1/listings/{lid}/ask", json={})).status_code == 422

    # Kayit: vekilin kimligiyle, soru metni ve numara yok
    with psycopg.connect(ADMIN) as c:
        rows = c.execute("""SELECT actor_kind, actor_node_id, direction, payload FROM core.events
                             WHERE owner_id = %s AND kind = 'agent_page_answer' ORDER BY created_at""", (org,)).fetchall()
        assert len(rows) == 7 and all(r[0] == "agent" and str(r[1]) == agent_id and r[2] == "outbound" for r in rows)
        assert [r[3]["topic"] for r in rows] == ["price", "hours", "order", "item", "other", "price", "other"]
        assert all(set(r[3]) == {"listing", "topic", "outcome", "mandate"} for r in rows)
        assert not any("0532" in str(r[3]) or "Kapora" in str(r[3]) for r in rows)
        # Gunluk sinir: dolunca kayit yazilmaz, false doner
        c.execute("SET ROLE n3_app")
        assert c.execute("SELECT core.agent_page_log(%s, 'price', 'answered', 7)", (lid,)).fetchone()[0] is False
        assert c.execute("SELECT core.agent_page_log(%s, 'price', 'answered', 8)", (lid,)).fetchone()[0] is True
        c.rollback()

    _use(cl, owner)
    v = (await cl.get("/v1/org/agent")).json()
    assert v["page"] == {"answered": 4, "redirect": 2, "unknown": 1}

    # Vekil durdurulunca sayfadan kalkar
    r = await cl.put("/v1/org/agent", json={"name": "Sayfa asistanı", "skills": base + ["sayfada_cevap"], "active": False})
    assert r.status_code == 200
    _use(cl, {})
    x = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert all(b["type"] != "ask" for b in x["screen"]["blocks"])
    assert (await cl.post(f"/v1/listings/{lid}/ask", json={"topic": "hours"})).status_code == 404
