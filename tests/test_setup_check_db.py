"""Kurulmamis veritabani adimi yonetimde adiyla ve komutuyla gorunur (app/setup_check.py)."""

import psycopg
import pytest

from app import setup_check
from tests.onayli import onayli
from tests.test_flow_db import ADMIN, client  # noqa: F401  (ayni fikstur)
from tests.test_booking_db import _guest

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@onayli("yonetim-kurulum")
async def test_missing_migration_is_named_with_its_command(client, monkeypatch):  # noqa: F811
    await _guest(client)
    iid = (await client.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})).json()["intent_id"]
    assert "setup" not in (await client.get("/v1/admin")).json()          # yonetici olmayana hic gelmez
    with psycopg.connect(ADMIN, autocommit=True) as c:
        me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
        c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', sha256(%s::text::bytea), now())",
                  (me, str(me)))
        c.execute("""UPDATE core.nodes SET attributes = attributes || '{"guest": false}' WHERE id = %s""", (me,))
        c.execute("SELECT core.admin_grant(%s, %s)", (me, ["owner"]))
    r = await client.get("/v1/admin")
    assert r.status_code == 200, r.text
    assert r.json()["setup"]["missing"] == []             # butun adimlar calistirildiysa eksik cikmaz
    funcs, tables, titles = setup_check.expected()
    file, _ = funcs["type_closed"]
    monkeypatch.setattr(setup_check, "expected", lambda: ({**funcs, "type_closed": (file, "baska govde")}, tables, titles))
    (x,) = (await client.get("/v1/admin")).json()["setup"]["missing"]
    assert x["file"] == file and x["title"] == titles[file] and x["command"].endswith(f"db/migrations/{file}")


def test_old_version_of_a_function_counts_as_missing(tmp_path):
    """Sonraki dosyanin ezdigi islev o dosyaya yazilir; birakilan islev aranmaz."""
    (tmp_path / "001_a.sql").write_text("-- ====\n-- 001 — İlk adım.\nCREATE TABLE IF NOT EXISTS core.t (a int);\n"
                                        "CREATE OR REPLACE FUNCTION core.f(p text) RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;\n"
                                        "CREATE FUNCTION core.g() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;\n", encoding="utf-8")
    (tmp_path / "002_b.sql").write_text("-- 002 — İkinci adım.\nCREATE OR REPLACE FUNCTION core.f(p text) RETURNS int LANGUAGE sql AS $$ SELECT 2 $$;\n"
                                        "DROP FUNCTION IF EXISTS core.g();\n", encoding="utf-8")
    funcs, tables, titles = setup_check.expected(tmp_path)
    assert funcs == {"f": ("002_b.sql", " SELECT 2 ")} and tables == {"t": "001_a.sql"}
    assert titles["001_a.sql"] == "İlk adım."
