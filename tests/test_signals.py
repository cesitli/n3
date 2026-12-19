"""On suzgec sinyalleri (katman 0). Veritabani kurali: db/tests/026_signals_test.sql; uctan uca: N3_TEST_ADMIN_URL ile."""
import json
from pathlib import Path

import psycopg
import pytest

import app.main
from app import signals
from app.agent import prompts
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

SEED = json.loads((Path(__file__).resolve().parent.parent / "db" / "seed" / "signals.json").read_text())["signals"]
ALL = tuple(s for s in (signals.make(x["key"], {k: v for k, v in x.items() if k != "key"}) for x in SEED) if s)


def _v(text: str) -> dict:
    return {d: v["value"] for d, v in signals.detect(text, ALL).items()}


def test_seed_is_valid_and_sector_free():
    assert len(ALL) == len(SEED) == 18
    assert {s.dimension for s in ALL} == set(signals.DIMENSIONS)
    assert len({s.key for s in ALL}) == len(ALL)


def test_detect_dimensions():
    assert _v("Kombim bozuldu acil yarın gelebilecek usta lazım, eve gelsin") == {
        "urgency": "high", "time": "tomorrow", "location": "home"}
    assert _v("Ucuz bir boyacı arıyorum, mahallemde olsun") == {"budget": "low", "location": "local"}
    assert _v("Online ingilizce dersi, acelem yok") == {"location": "online_only", "urgency": "low"}
    assert _v("Mutfakta yangın çıktı") == {"urgency": "emergency"}
    assert _v("Bu hafta sonu boya yaptırmak istiyorum") == {"time": "this_week"}


def test_word_boundaries_and_suffixes():
    assert _v("Ev temizliği") == {}                     # "evde" degil
    assert _v("Acilen tesisatçı") == {"urgency": "high"}   # acil* ek alir
    assert _v("hemencecik") == {}                       # hemen tam kelime
    assert _v("İnternet arızası") == {}                 # "internet uzerinden" ifadesi aranir
    assert _v("ACELEM YOK, düşünüyorum")["urgency"] == "low"   # uzun ifade "acele*" eslesmesini bastirir
    assert signals.detect("", ALL) == {} and signals.detect("acil", ()) == {}


def test_strongest_wins_and_outputs():
    f = signals.detect("acil ama belki haftaya", ALL)
    assert f["urgency"]["value"] == "high" and f["time"]["value"] == "next_week"
    assert signals.for_record(f) == {"urgency": "aciliyet_yuksek", "time": "zaman_gelecek_hafta"}
    assert signals.for_model(f)[0] == 'Aciliyet: Acil ("acil")'


def test_bad_rows_are_skipped():
    assert signals.make("x", {"dimension": "renk", "words": ["a"], "weight": 0.5, "label": "x", "value": "y"}) is None
    assert signals.make("x", {"dimension": "time", "words": [], "weight": 0.5, "label": "x", "value": "y"}) is None
    assert signals.make("x", {"dimension": "time", "words": ["bugün"], "weight": 3, "label": "x", "value": "y"}) is None
    assert signals.make("x", {"dimension": "time"}) is None


def test_inactive_by_default_and_prompt():
    assert signals.load([]) == () and signals.detect("acil") == {}
    assert "on_sinyaller" in prompts.CONVERSE_SYSTEM and prompts.CONVERSE_VERSION == "converse/v15"


# ---------------------------------------------------------------------------
# Uctan uca: onaylanan sinyal talep kaydina yazilir; onerilen kullanilmaz
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_signals_reach_intent(client):  # noqa: F811
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.signal_check(text, jsonb)')").fetchone()[0]:
            pytest.skip("026_signals.sql yuklu degil")
        keys = ["aciliyet_yuksek", "konum_adres"]
        prev = c.execute("SELECT name, status, visibility FROM core.nodes WHERE owner_id IS NULL AND kind = 'signal'"
                         " AND name = ANY(%s)", (keys + ["zaman_yarin"],)).fetchall()
        c.execute("UPDATE core.nodes SET status = 'active', visibility = 'public'"
                  " WHERE owner_id IS NULL AND kind = 'signal' AND name = ANY(%s)", (keys,))
    try:
        async with app.main.anon_tx() as conn:
            assert await signals.refresh(conn) >= 2
        await _guest(client)
        r = await client.post("/v1/chat", json={"message": "Musluk damlatıyor, acil tesisatçı eve gelsin"})
        assert r.status_code == 200, r.text
        iid = r.json()["intent_id"]
        with psycopg.connect(ADMIN, autocommit=True) as c:
            sig, me = c.execute("SELECT constraints -> 'signals', owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()
            assert sig == {"urgency": "aciliyet_yuksek", "location": "konum_adres"}
            assert (await client.post("/v1/admin/signals/zaman_yarin", json={"action": "activate"})).status_code == 403
            c.execute("SELECT core.admin_grant(%s, '{catalog}')", (me,))
        # katalog yoneticisi: liste ve karar (denetim izine yazilir)
        v = (await client.get("/v1/admin")).json()
        assert {"aciliyet_yuksek", "zaman_yarin"} <= {g["key"] for g in v["signals"]}
        assert next(g for g in v["signals"] if g["key"] == "zaman_yarin")["status"] == "proposed"
        assert (await client.post("/v1/admin/signals/zaman_yarin", json={"action": "activate"})).status_code == 200
        assert (await client.post("/v1/admin/signals/yok_boyle", json={"action": "activate"})).status_code == 404
        assert (await client.post("/v1/admin/signals/zaman_yarin", json={"action": "sil"})).status_code == 422
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            for name, st, vis in prev:
                c.execute("UPDATE core.nodes SET status = %s, visibility = %s WHERE owner_id IS NULL AND kind = 'signal'"
                          " AND name = %s", (st, vis, name))
        signals.load([])
