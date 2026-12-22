"""Sayfa kurulumu veriden gelir ve yayinlanan sayfalardan ogrenir (081)."""
import json
import re
import uuid

import psycopg
import pytest

from app import actions
from app.agent import booking, pagelearn
from tests.test_admin_templates_db import _admin, _as, _jar, clean  # noqa: F401  (fixture)
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
PAGE = {"caps": ["booking", "quote"], "units": ["seans"], "hours": {"days": [2, 3, 4, 5, 6], "open": "10:00", "close": "20:00"},
        "step": 60, "items": [{"k": "tenisdersi", "name": "Tenis dersi", "minutes": 60}]}


def _learn(c, t, n, page):
    for _ in range(n):
        i = uuid.uuid4()
        c.execute("INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) "
                  "VALUES (%s, %s, 'person', 'K', 'private', 'active', 'user')", (i, i))
        c.execute("SELECT set_config('app.owner_id', %s, false)", (str(i),))
        assert c.execute("SELECT core.setup_observe(%s, %s)", (t, json.dumps(page))).fetchone()[0]
    r = c.execute("SELECT data FROM core.setup_learned(%s)", ([t],)).fetchone()
    return r and r[0]


@pytest.fixture
def new_type():
    t = "deneme_" + uuid.uuid4().hex[:8]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes) VALUES (NULL, 'type', %s, 'public', "
                  "'active', 'seed', %s)", (t, json.dumps({"label": "Tenis kortu", "tier": "emerging", "words": [t]})))
        yield c, t
        c.execute("DELETE FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = %s", (t,))


def test_value_is_suggested_after_five_businesses(new_type):
    c, t = new_type
    assert _learn(c, t, 4, PAGE) is None
    d = _learn(c, t, 1, {**PAGE, "units": ["saat"], "items": [*PAGE["items"], {"k": "kiralikraket", "name": "Kiralık raket"}]})
    assert d["hours"] == PAGE["hours"] and d["step"] == 60 and set(d["caps"]) == {"booking", "quote"}
    assert d["items"] == [{"name": "Tenis dersi", "minutes": 60}] and "units" not in d      # 4 seans + 1 saat: ikisi de 5 degil


def test_bad_record_is_refused(new_type):
    c, t = new_type
    for bad in ({"items": [{"k": "x", "name": "https://x.example"}]}, {"hours": {"days": [9], "open": "10:00", "close": "20:00"}},
                {"step": 7}, {"caps": ["Büyük Harf"]}):
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            _learn(c, t, 1, {**PAGE, **bad})


async def test_new_page_starts_with_what_the_type_uses(client, new_type):  # noqa: F811
    c, t = new_type
    _learn(c, t, 5, PAGE)
    from app.catalog import fetch
    from app.db.pool import owner_tx

    async with owner_tx(uuid.uuid4()) as conn:
        await fetch(conn, t)
        await pagelearn.warm(conn, [t])
    d = booking.defaults("Kort açtım", None, t)
    assert (d["days"], d["open"], d["close"], d["step"]) == ([2, 3, 4, 5, 6], "10:00", "20:00", 60)
    assert d["services"] == [{"name": "Tenis dersi", "minutes": 60, "unit": "ders"}] and d["capabilities"] == ["booking", "quote"]
    assert booking.page_units(t)[0] == "seans" and "m²" in booking.page_units(t)
    x = booking.type_choice(booking.get_type(t))
    assert x["hours"]["open"] == "10:00" and x["services"][0]["name"] == "Tenis dersi"
    assert booking.defaults("x", None, "diger")["open"] == actions.page_setup().hours["open"]      # ogrenilen yoksa kayit


async def test_admin_edits_the_setup_and_seed_does_not_undo_it(client, clean):  # noqa: F811
    from pathlib import Path

    cl = await _admin(client, clean)
    row = lambda v: next(x for x in v["actions"] if x["key"] == "offer_booking")
    was = row((await cl.get("/v1/admin")).json())
    s = was["edit"]["setup"]
    new = {"units": [*s["units"], "ton"], "hours": {"days": [1, 2, 3, 4, 5], "open": "08:00", "close": "17:00"},
           "module_words": {m["key"]: m["words"] for m in s["module_words"]} | {"rental": ["kirali", "tekne"]},
           "unit_words": {**s["unit_words"], "Tabak": ["mantı"]}}
    url, body = "/v1/admin/actions/offer_booking", {"action": "edit", "seen": was["updated_at"], "edit": {"setup": new}}
    try:
        assert (await cl.post(url, json=body)).status_code == 200
        assert (await cl.post(url, json=body)).status_code == 409                                   # eski ekran
        seen = row((await cl.get("/v1/admin")).json())["updated_at"]
        for bad in ({"units": ["https://x"]}, {"unit_words": {"5 TL": ["bal"]}}, {"hours": {"days": [1], "open": "18:00", "close": "09:00"}}, {"module_words": {"yok": ["ab"]}}):
            assert (await cl.post(url, json={**body, "seen": seen, "edit": {"setup": {**new, **bad}}})).status_code == 422, bad
        assert (await cl.post(url, json={**body, "seen": seen, "edit": {"risk": "normal"}})).status_code == 422
        # tohum yeniden yazilir (031'in kendi sorgusu): yoneticinin duzenledigi kalir
        root = Path(__file__).parent.parent
        sql = re.search(r"WITH seed AS \(.*?AS islem_yazildi FROM ins;", (root / "db/migrations/031_actions.sql").read_text(encoding="utf-8"), re.DOTALL)
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("SET search_path = core, extensions, pg_catalog")
            seed = (root / "db/seed/actions.json").read_text(encoding="utf-8")
            c.execute(sql.group(0).replace(":'actions'", psycopg.sql.Literal(seed).as_string(c)))
        after = row((await cl.get("/v1/admin")).json())
        assert after["edit"]["setup"]["hours"] == new["hours"] and "ton" in after["edit"]["setup"]["units"] and after["edit"]["mine"] == ["setup"]
        from app.db.pool import owner_tx

        async with owner_tx(uuid.uuid4()) as conn:
            await actions.refresh(conn)
        assert actions.page_setup().hours["open"] == "08:00" and actions.page_setup().words["rental"] == ("kirali", "tekne")
        assert actions.page_setup().unit_words["tabak"] == ("manti",)
        assert actions.page_setup().hours["horizon_days"] == 14                                     # formda olmayan ayar korunur
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("DELETE FROM core.action_edits")
            c.execute("UPDATE core.nodes SET attributes = jsonb_set(attributes, '{setup}', %s) WHERE owner_id IS NULL AND kind = 'action' "
                      "AND name = 'offer_booking'", (json.dumps(actions.page_setup_seed()),))
        actions.set_current(None)
