"""Kurumun AI vekili (046), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Vekil kurumun kendi aktorudur (agent dugumu, tur 'ai'); yetkisini yonetme yetkili uye verir (yetki belgesi,
surumlu). Gelenlere (mesaj birakma, bekleyen randevu ve siparis) oneri ve taslak yazar; onaylayan, reddeden ve
WhatsApp'tan gonderen uyedir. Para/hukuk/saglik gecen kayitta icerik yazmaz. Her is kimin yaptigiyla kayda gecer.
"""
import psycopg

from tests.test_auth_db import _account
from tests.test_flow_db import ADMIN
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_org_branches_db import _page
from tests.test_orgs_db import _jar, _use
from tests.test_phone_db import client  # noqa: F401,F811
from tests.test_phone_db import pytestmark  # noqa: F401

SHOP = {
    "business_name": "Vekil Kuaför", "business_type": "kuafor",
    "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 450},
                 {"name": "Şampuan", "minutes": 30, "price_try": 120, "stock": 5}],
    "capabilities": ["booking", "order"], "delivery": [{"kind": "pickup"}],
    "days": [1, 2, 3, 4, 5, 6, 7], "open": "08:00", "close": "22:00",
    "step": 30, "capacity": 1, "horizon_days": 14, "min_notice": 0,
    "place": {"city": "Samsun", "district": "ilkadım", "neighborhood": "Kale"},
}


async def _customer(cl) -> None:
    from app import ratelimit

    ratelimit.reset()   # dogrulama kodu siniri surec ici (tek IP): her musteri yeni bir kisi
    await _account(cl)


async def _book(cl, lid: str, name: str, note: str = "") -> str:
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi"})).json()
    day = next(x["date"] for x in s["days"] if x["free"])
    s = (await cl.get(f"/v1/listings/{lid}/slots", params={"services": "Saç kesimi", "day": day})).json()
    slot = next(x["time"] for x in s["slots"] if x["free"])
    r = await cl.post(f"/v1/listings/{lid}/book", json={"services": ["Saç kesimi"], "day": day, "time": slot,
                                                        "name": name, "phone": "0532 111 22 33", "note": note,
                                                        "consent": True})
    assert r.status_code == 200, r.text
    return r.json()["booking_id"]


async def test_org_agent(client):
    cl = client
    await _account(cl)
    r = await cl.post("/v1/orgs", json={"type": "limited", "name": "Vekil Ltd"})
    org = r.json()["org"]["id"]
    assert (await cl.post(f"/v1/orgs/{org}/act")).status_code == 200
    _, lid = await _page(cl, SHOP)
    owner = _jar(cl)

    # Vekil yokken: ayarlar varsayilan islerle gelir, gelenler bos
    v = (await cl.get("/v1/org/agent")).json()
    assert v["agent"] is None and v["manage"] is True and v["default_name"] == "Vekil Ltd asistanı"
    assert {s["key"]: s["on"] for s in v["skills"]} == {"gelenler": True, "karar_onerisi": True, "taslak": True,
                                                         "model_ile_yaz": False}
    assert (await cl.get("/v1/org/agent/inbox")).json() == {"agent": None, "items": []}

    # Gecersiz yetki: bilinmeyen is, on kosulu acik olmayan is, bos liste
    for skills in (["gelenler", "odeme_al"], ["gelenler", "model_ile_yaz"], []):
        r = await cl.put("/v1/org/agent", json={"name": "Asistan", "skills": skills})
        assert r.status_code == 422, r.text

    r = await cl.put("/v1/org/agent", json={"name": "Asistan", "skills": ["gelenler", "karar_onerisi", "taslak"]})
    assert r.status_code == 200, r.text
    agent_id = r.json()["id"]
    v = (await cl.get("/v1/org/agent")).json()
    assert v["agent"]["id"] == agent_id and v["agent"]["type"] == "ai" and v["agent"]["active"] is True
    assert sorted(v["agent"]["skills"]) == ["gelenler", "karar_onerisi", "taslak"]
    assert len(v["history"]) == 1

    # Musteriler: biri fiyat soran mesaj, biri kapora soran mesaj, biri randevu, biri siparis
    _use(cl, {})
    await _customer(cl)
    r = await cl.post(f"/v1/listings/{lid}/interest", json={"phone": "0532 222 33 44", "consent": True,
                                                            "note": "Saç kesimi ne kadar, cumartesi açık mısınız?"})
    assert r.status_code == 200, r.text
    await _customer(cl)
    r = await cl.post(f"/v1/listings/{lid}/interest", json={"phone": "0532 333 44 55", "consent": True,
                                                            "note": "Kapora istiyor musunuz, iade var mı?"})
    assert r.status_code == 200, r.text
    await _customer(cl)
    bid = await _book(cl, lid, "Ayşe")
    await _customer(cl)
    r = await cl.post(f"/v1/listings/{lid}/order", json={"items": [{"name": "Şampuan", "qty": 2}], "delivery": "pickup",
                                                         "name": "Fatma", "phone": "0532 444 55 66", "consent": True})
    assert r.status_code == 200, r.text

    # Kurum adina: gelenler, oneri ve taslak
    _use(cl, owner)
    box = (await cl.get("/v1/org/agent/inbox")).json()
    assert box["agent"]["name"] == "Asistan"
    by_kind = {}
    for it in box["items"]:
        by_kind.setdefault(it["kind"], []).append(it)
    assert len(by_kind["interest"]) == 2 and len(by_kind["booking"]) == 1 and len(by_kind["order"]) == 1
    price_q = next(i for i in by_kind["interest"] if "Saç" in i["note"])
    assert price_q["risk"] is None and price_q["suggest"]["action"] == "reply"
    reply = price_q["texts"]["reply"]
    assert "Saç kesimi için liste fiyatımız 450 TL" in reply and "Her gün 08:00–22:00" in reply
    assert f"/is/{lid}" in reply and price_q["by"] == "rules"
    money = next(i for i in by_kind["interest"] if "Kapora" in i["note"])
    assert money["risk"]["key"] == "money" and money["suggest"]["action"] == "look"
    assert "450" not in money["texts"]["reply"] and "dönecek" in money["texts"]["reply"]
    bk = by_kind["booking"][0]
    assert bk["id"] == bid and bk["suggest"]["action"] == "approve" and "Ayşe" in bk["texts"]["approve"]
    od = by_kind["order"][0]
    assert od["suggest"]["action"] == "approve" and "2 × Şampuan" in od["texts"]["approve"]
    assert "240 TL" in od["texts"]["approve"]
    # Ikinci acilis ayni taslaklari dondurur (is basina tek taslak)
    box2 = (await cl.get("/v1/org/agent/inbox")).json()
    assert sorted(i["draft_id"] for i in box2["items"]) == sorted(i["draft_id"] for i in box["items"])

    # Uye: randevuyu onaylar (L3), sonra WhatsApp'tan haber verir (metni degistirerek)
    r = await cl.post(f"/v1/org/agent/drafts/{bk['draft_id']}", json={"action": "approve"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed" and r.json()["wa_url"].startswith("https://wa.me/905321112233?text=")
    r = await cl.post(f"/v1/org/agent/drafts/{bk['draft_id']}", json={"action": "decline"})
    assert r.status_code == 409, r.text
    r = await cl.post(f"/v1/org/agent/drafts/{bk['draft_id']}", json={"action": "send", "text": "Ayşe Hanım, randevunuz tamam."})
    assert r.status_code == 200 and "wa.me/905321112233" in r.json()["wa_url"]
    # Mesaj birakana cevap: gonder; kapora soran: kapat. Ikisi de listeden duser.
    r = await cl.post(f"/v1/org/agent/drafts/{price_q['draft_id']}", json={"action": "send", "text": reply})
    assert r.status_code == 200 and "wa.me/905322223344" in r.json()["wa_url"]
    assert (await cl.post(f"/v1/org/agent/drafts/{price_q['draft_id']}", json={"action": "send", "text": "x"})).status_code == 409
    r = await cl.post(f"/v1/org/agent/drafts/{money['draft_id']}", json={"action": "approve"})
    assert r.status_code == 422, r.text
    assert (await cl.post(f"/v1/org/agent/drafts/{money['draft_id']}", json={"action": "dismiss"})).status_code == 200
    # Siparis reddi
    r = await cl.post(f"/v1/org/agent/drafts/{od['draft_id']}", json={"action": "decline"})
    assert r.status_code == 200 and r.json()["status"] == "declined"
    assert (await cl.get("/v1/org/agent/inbox")).json()["items"] == []

    # Kim yapti izi: vekil hazirladi (actor_kind agent), uye gonderdi (kisinin kimligi)
    v = (await cl.get("/v1/org/agent")).json()
    acts = [x["action"] for x in v["log"]]
    assert sorted(acts) == ["approve", "decline", "dismiss", "send", "send"]
    sent = [x for x in v["log"] if x["action"] == "send"]
    assert sorted(x["edited"] for x in sent) == [False, True]
    with psycopg.connect(ADMIN) as c:
        rows = c.execute("""SELECT actor_kind, actor_node_id, kind FROM core.events
                             WHERE owner_id = %s AND kind IN ('agent_draft', 'agent_draft_used')""", (org,)).fetchall()
        drafts = [r for r in rows if r[2] == "agent_draft"]
        uses = [r for r in rows if r[2] == "agent_draft_used"]
        assert len(drafts) == 4 and all(r[0] == "agent" and str(r[1]) == agent_id for r in drafts)
        assert len(uses) == 5 and all(r[0] == "user" and r[1] is not None and str(r[1]) != org for r in uses)
        # Yetki belgesi: ozel, vekile bagli, otomatik kabul yok
        m = c.execute("""SELECT visibility, attributes FROM core.nodes WHERE owner_id = %s AND kind = 'mandate'
                          AND status = 'active'""", (org,)).fetchall()
        assert len(m) == 1 and m[0][0] == "private" and m[0][1]["agent_id"] == agent_id
        try:
            c.execute("UPDATE core.nodes SET attributes = attributes || '{\"skills\": [\"gelenler\"]}' "
                      "WHERE owner_id = %s AND kind = 'mandate' AND status = 'active'", (org,))
            raise AssertionError("yetki belgesi degismemeli")
        except psycopg.errors.InvalidParameterValue:
            c.rollback()

    # Yetki degisir (yeni surum), vekil durdurulur: gelenler bos, taslak yazilamaz
    r = await cl.put("/v1/org/agent", json={"name": "Asistan", "skills": ["gelenler"], "active": False})
    assert r.status_code == 200 and r.json()["id"] == agent_id
    v = (await cl.get("/v1/org/agent")).json()
    assert v["agent"]["active"] is False and v["agent"]["skills"] == ["gelenler"] and len(v["history"]) == 2
    box = (await cl.get("/v1/org/agent/inbox")).json()
    assert box["agent"]["active"] is False and box["items"] == []
    with psycopg.connect(ADMIN) as c:
        n = c.execute("""SELECT count(*) FROM core.nodes WHERE owner_id = %s AND kind = 'mandate'""", (org,)).fetchone()[0]
        assert n == 2

    # Kurum adina calismayan (kendi hesabinda): ucler kapali
    _use(cl, {k: v for k, v in _jar(cl).items() if k != "n3_as"})
    assert (await cl.get("/v1/org/agent")).status_code == 409
    assert (await cl.get("/v1/org/agent/inbox")).status_code == 409


async def test_agent_skill_paths(client):
    """Yalniz 'gelenler' acikken oneri ve taslak yazilmaz; vekil kayitlari toplar."""
    cl = client
    await _account(cl)
    org = (await cl.post("/v1/orgs", json={"type": "dernek", "name": "Vekil Derneği"})).json()["org"]["id"]
    assert (await cl.post(f"/v1/orgs/{org}/act")).status_code == 200
    _, lid = await _page(cl, SHOP)
    owner = _jar(cl)
    assert (await cl.put("/v1/org/agent", json={"name": "Dernek asistanı", "skills": ["gelenler"]})).status_code == 200
    _use(cl, {})
    await _customer(cl)
    await _book(cl, lid, "Ali", note="Dizimde ağrı var, ona göre")
    _use(cl, owner)
    it = (await cl.get("/v1/org/agent/inbox")).json()["items"][0]
    assert it["kind"] == "booking" and it["risk"]["key"] == "health"
    assert it["suggest"] is None and it["texts"] == {}
    # Onay hala uyenin elinde (vekil onerisi olmasa da)
    r = await cl.post(f"/v1/org/agent/drafts/{it['draft_id']}", json={"action": "approve"})
    assert r.status_code == 200 and r.json()["status"] == "confirmed" and "wa_url" not in r.json()
