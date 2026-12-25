"""Sablonun kullanimla ogrenmesi, veritabaninda (N3_TEST_ADMIN_URL)."""
import json
import uuid

import psycopg
import pytest

from tests.test_dynamic_cards_db import _answer, _card, _pick, script  # noqa: F401  (fixture)
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture
def db():
    """Her sey geri alinir. use(kisi, ...) o kullanici olarak yazar, get(kisi) o kullanicinin gordugunu doner."""
    with psycopg.connect(ADMIN) as c:
        c.execute("SET LOCAL search_path = core, extensions, pg_catalog")
        t = "deneme_" + uuid.uuid4().hex[:8]
        c.execute("INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes) "
                  "VALUES (NULL, 'type', %s, 'public', 'active', 'seed', %s)", (t, json.dumps({"label": "Deneme"})))

        class Db:
            conn, type = c, t

            def person(self):
                i = uuid.uuid4()
                c.execute("INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) "
                          "VALUES (%s, %s, 'person', 'K', 'private', 'active', 'user')", (i, i))
                return i

            def use(self, who, field="renk", answered=True, action="buy", **kw):
                c.execute("SELECT set_config('app.owner_id', %s, true)", (str(who),))
                item = {"field": field, "label": f"{field}?", "label_k": field, "answered": answered,
                        "comp": {"type": "single_select", "options": ["Siyah", "Beyaz"]}, **kw}
                return c.execute("SELECT core.template_observe(%s, %s, %s)", (self.type, action, json.dumps([item]))).fetchone()[0]

            def get(self, who, action="buy"):
                c.execute("SELECT set_config('app.owner_id', %s, true)", (str(who),))
                return c.execute("SELECT field, status, rare FROM core.template_get(%s, %s)", ([self.type], action)).fetchall()
        yield Db()
        c.rollback()


def test_new_question_is_only_for_its_user_until_five_people_answer(db):
    people, other = [db.person() for _ in range(5)], db.person()
    for p in people[:4]:
        assert db.use(p) == 1
        db.use(p)            # ayni kisi iki kez sayilmaz
    assert db.get(people[0]) == [("renk", "proposed", False)] and db.get(other) == []
    db.use(people[4])
    assert db.get(other) == [("renk", "active", False)]
    assert db.get(other, "rent") == []        # baska islemin sablonu ayridir


def test_money_question_never_opens_by_usage(db):
    for p in [db.person() for _ in range(6)]:
        db.use(p, "butce", hold="money")
    assert db.get(db.person()) == []


def test_skipped_question_drops_and_useful_one_leads(db):
    people = [db.person() for _ in range(10)]
    for i, p in enumerate(people):
        db.use(p, "renk")
        db.use(p, "kutu", answered=i < 5)
    for p in people:
        db.use(p, "kutu", answered=False)
    rows = db.get(db.person())
    assert rows == [("renk", "active", False), ("kutu", "active", True)]


def test_same_question_with_another_id_is_one_record(db):
    a, b = db.person(), db.person()
    db.use(a, "renk", label_k="rengi ne")
    db.use(b, "ton", label_k="rengi ne")
    assert db.get(b) == [("renk", "proposed", False)]


def test_bad_shape_is_refused(db):
    p = db.person()
    for comp in ({"type": "location"}, {"type": "single_select"}, {"type": "text", "html": 1},
                 {"type": "single_select", "options": ["https://x.example"]}):
        with pytest.raises(psycopg.errors.InvalidParameterValue), db.conn.transaction():
            db.use(p, "kotu", comp=comp)


def test_successful_outcome_marks_the_answered_questions(db):
    p, c = db.person(), db.conn
    db.use(p)
    db.use(p, "kutu", answered=False)
    iid = c.execute("""INSERT INTO core.intents (owner_id, kind, goal_summary, ttl_expires_at, state, constraints)
                       VALUES (%s, 'buy', 'x', now() + interval '1 day', 'active', %s) RETURNING id""",
                    (p, json.dumps({"type": db.type, "answers": [{"id": "renk"}, {"id": "kutu"}]}))).fetchone()[0]
    c.execute("SELECT core.close_intent(%s, 'agreed_offline', '{}')", (iid,))
    rows = c.execute("""SELECT f.field, u.finished FROM core.template_use u JOIN core.template_fields f ON f.id = u.field_id
                         WHERE u.owner_id = %s ORDER BY 1""", (p,)).fetchall()
    assert rows == [("kutu", False), ("renk", True)]


async def test_question_asked_once_builds_the_next_card_without_the_model(client, script):  # noqa: F811
    turn = {"reply": "Bakalım.", "kind": "buy", "object": "ukulele", "goal_summary": "Ukulele almak",
            "card": _card(_pick("boy", "Hangi boy?", "Soprano", "Tenor"), {"type": "text", "id": "tel", "label": "Telefon numaran?"})}
    done = {**turn, "ready": True, "card": None}
    p = script(turn, done, *[None] * 6)
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Ukulele satın almak istiyorum"})).json()
    assert [c["id"] for c in r["card"]["components"]] == ["boy"]         # kisisel bilgi sorusu karttan cikar
    await _answer(cl, r["card"], {"boy": {"value": "o1"}})
    r2 = (await cl.post("/v1/chat", json={"message": "Ukulele satın almak istiyorum", "new": True})).json()
    sent = json.loads(p.calls[2].split("\n\nOnceki")[0])
    assert sent["sablon"]["islem"] == "buy" and sent["sablon"]["sorular"][0]["secenekler"] == ["Soprano", "Tenor"]
    assert [c["id"] for c in r2["card"]["components"]] == ["boy"] and r2["card"]["provenance"]["source"] == "fallback"
    # baska bir kullanici henuz gormez
    r3 = (await (await _guest(client)).post("/v1/chat", json={"message": "Ukulele satın almak istiyorum"})).json()
    assert [c["id"] for c in r3["card"]["components"]] == ["detail"]
