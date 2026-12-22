"""Yonetim › sablonlar (080) uctan uca: modelin onerdigi soruyu gor, duzenle, kapat, ekle; kullanicinin kartina etkisi."""
import json

import psycopg
import pytest

from tests.test_dynamic_cards_db import _answer, _card, _pick, script  # noqa: F401  (fixture)
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
T = "/v1/admin/templates"
SAY = "Mandolin satın almak istiyorum"


@pytest.fixture
def clean():
    """Yonetici yetkisi ve bu testin sablon kayitlari sonda geri alinir."""
    ids: list[str] = []
    yield ids
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DELETE FROM core.template_fields WHERE type_id IN (SELECT id FROM core.nodes WHERE kind = 'type' AND name = 'mandolin')")
        c.execute("UPDATE core.admins SET revoked_at = now() WHERE node_id = ANY(%s::uuid[])", (ids,))


async def _admin(cl, clean, role="catalog"):
    cl = await _guest(cl)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        me = c.execute("SELECT id FROM core.nodes WHERE kind = 'person' ORDER BY created_at DESC, id DESC LIMIT 1").fetchone()[0]
        c.execute("SELECT core.admin_grant(%s, %s)", (me, [role]))
    clean.append(str(me))
    return cl


def _jar(cl):
    return cl.cookies.get("n3_oturum")


def _as(cl, jar):
    cl.cookies.clear()
    cl.cookies.set("n3_oturum", jar)
    return cl


async def _ids(cl):
    r = (await (await _guest(cl)).post("/v1/chat", json={"message": SAY})).json()
    return r["card"]["components"]


async def _qs(cl):
    return (await cl.get(f"{T}/questions", params={"action": "buy", "type_key": "mandolin"})).json()["questions"]


async def test_admin_edits_closes_and_adds_questions(client, script, clean):  # noqa: F811
    turn = {"reply": "Bakalım.", "kind": "buy", "object": "mandolin", "goal_summary": "Mandolin almak",
            "card": _card(_pick("govde", "Gövdesi nasıl?", "Düz", "Bombeli"), _pick("butce", "Bütçen ne kadar?", "Az", "Çok"))}
    done = {**turn, "ready": True, "card": None}
    script(turn, done, *[None] * 9)
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": SAY})).json()
    await _answer(cl, r["card"], {"govde": {"value": "o1"}, "butce": {"value": "o0"}})
    assert (await cl.get(T)).status_code == 403                          # yetkisiz goremez
    boss = _jar(await _admin(cl, clean))

    v = (await cl.get(T, params={"show": "waiting", "q": "MANDOLİN"})).json()
    g = v["groups"][0]
    assert (g["type_key"], g["action_key"], g["waiting"], g["proposed"]) == ("mandolin", "buy", 1, 2) and v["waiting"] >= 1
    assert (await cl.get(T, params={"q": "bütçen ne"})).json()["groups"]
    q = {x["field"]: x for x in await _qs(cl)}
    assert q["butce"]["waits"] and q["butce"]["hold"] == "money" and not q["butce"]["verified"]
    assert q["govde"]["source"] == "model" and q["govde"]["answered"] == 1 and q["govde"]["shape"] == "Tek seçim: Düz, Bombeli"
    assert "Bombeli" not in json.dumps({k: x for k, x in q["govde"].items() if k not in ("comp", "shape")})

    # duzenleme: soru yoneticinin olur, herkese acilir; model yokken de kartta yoneticinin hali gorunur
    new = {"label": "Gövde biçimi nedir?", "type": "single_select", "options": ["Yuvarlak", "Yassı", "Diğer"]}
    url = f"{T}/{q['govde']['id']}"
    assert (await cl.post(url, json={"action": "edit", "seen": q["govde"]["seen"], "question": new})).status_code == 200
    assert (await cl.post(url, json={"action": "archive", "seen": q["govde"]["seen"]})).status_code == 409   # eski ekran
    comps = await _ids(cl)
    assert [(c["id"], c["label"]) for c in comps] == [("govde", "Gövde biçimi nedir?")]     # tutar sorusu acilmadi
    assert [o["label"] for o in comps[0]["options"]][:2] == ["Yuvarlak", "Yassı"]

    # onay: tutar sorusu acilir. Kapatma: soru kimseye sorulmaz
    _as(cl, boss)
    q = {x["field"]: x for x in await _qs(cl)}
    assert (await cl.post(f"{T}/{q['butce']['id']}", json={"action": "approve", "seen": q["butce"]["seen"]})).json()["status"] == "active"
    assert (await cl.post(url, json={"action": "archive", "seen": q["govde"]["seen"]})).json()["status"] == "archived"
    assert [c["id"] for c in await _ids(cl)] == ["butce"]

    # kapatilan soruyu model yine sorarsa karttan cikar
    _as(cl, boss)
    script({**turn, "card": _card(_pick("baska_id", "Gövde biçimi nedir?", "Düz", "Bombeli"), _pick("tel_sayisi", "Kaç telli?", "8", "10"))})
    assert [c["id"] for c in await _ids(cl)] == ["tel_sayisi"]

    # ekleme: ayni denetim; denetim izinde okunur ad
    _as(cl, boss)
    add = {"type_key": "mandolin", "action": "buy", "question": {"label": "Kılıfı olsun mu?", "type": "single_select", "options": ["Evet", "Hayır"]}}
    assert (await cl.post(T, json=add)).status_code == 200
    assert (await cl.post(T, json=add)).status_code == 409
    for bad in ({"label": "Telefon numaran nedir?", "type": "text"}, {"label": "Hangi renk?", "type": "single_select", "options": ["Tek"]},
                {"label": "Kaç yıllık?", "type": "range"}, {"label": "Bak https://x.example", "type": "text"}):
        assert (await cl.post(T, json={**add, "question": bad})).status_code == 422, bad
    assert (await cl.post(T, json={**add, "type_key": None})).status_code == 422
    with psycopg.connect(ADMIN) as c:
        logs = c.execute("SELECT action, payload ->> 'key' FROM core.admin_log WHERE admin_id = %s AND action LIKE 'template.%%' ORDER BY id", (clean[0],)).fetchall()
    assert [x[0] for x in logs] == ["template.edit", "template.approve", "template.archive", "template.add"]
    assert logs[3][1].startswith("Kılıfı olsun mu? (")


async def test_types_are_searched_without_turkish_letters(client, clean):  # noqa: F811
    cl = await _admin(client, clean)
    a, b = [(await cl.get(f"{T}/types", params={"q": x})).json()["types"] for x in ("KUAFÖR", "kuafor")]
    assert a and a == b

