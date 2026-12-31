"""Islem sozlugu (031, action_schema v1). Veritabani kurali: db/tests/031_actions_test.sql; uctan uca: N3_TEST_ADMIN_URL ile.

Ilk kisim veritabani istemez: tohum bugunku davranisi aynen verir, yeni islem yalniz veriyle eklenir.
"""
import json
import re
from pathlib import Path

import psycopg
import pytest

import app.main
from app import actions, catalog, modules
from app.agent import jobs, journeys, prompts
from app.agent.intents import TurnOut as ModelOut
from app.agent.match import side_of
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _reset():
    yield
    actions.set_current(None)


def _rows(extra: list[dict] = (), drop: tuple[str, ...] = ()) -> list[tuple[str, dict]]:
    data = json.loads(actions.SEED_PATH.read_text(encoding="utf-8"))["actions"] + list(extra)
    return [(d["key"], {k: v for k, v in d.items() if k != "key"}) for d in data if d["key"] not in drop]


CILINGIR = {"key": "cilingir", "label": "Çilingir çağırmak", "side": "demand", "entry": ["chat"], "flow": "quote",
            "local": True, "counterpart": "çilingirlerden", "hint": "kapida kaldim, kilit acma, anahtar.",
            "steps": [{"id": "ask", "primitive": "advance", "confirm": "self"}], "outcomes": ["agreed_offline", "gave_up"],
            "risk": "normal", "order": 15}


def test_seed_keeps_todays_behaviour():
    """Kodda sabit olan listeler artik tohumdan geliyor; davranis ayni kalmali."""
    assert actions.current().source == "seed"
    assert journeys.routes() == ("get_service", "sell_asset", "create_listing", "buy", "rent", "booking", "plan_event", "solve", "auction", "reverse_auction")
    assert journeys.ROUTES == journeys.routes()
    assert {k for k in actions.current().items if actions.is_local(k)} == {"get_service", "booking", "reverse_auction"}
    assert catalog.SERVICE_ROUTES == {"get_service", "booking"}
    assert {k for k in actions.current().items if actions.is_listing(k)} == {"sell_asset", "auction", "create_listing"}
    assert {k: actions.counterpart(k) for k in journeys.routes()} == {
        "get_service": "ustalardan", "sell_asset": "alıcılardan", "auction": "teklif verenlerden", "reverse_auction": "teklif verenlerden", "create_listing": "alıcılardan",
        "buy": "satıcılardan", "rent": "kişilerden", "booking": "işletmelerden", "plan_event": "katılanlarla", "solve": actions.counterpart("solve")}
    assert journeys.kinds() == set(journeys.routes()) | {"smalltalk", "answer", "unclear", "offer_booking", "manage", "new_action"}
    assert side_of("sell_asset") == "supply" and side_of("buy") == "demand" and side_of("offer_booking") == "demand"
    assert prompts.converse_version() == "converse/v54"


def test_side_of_the_job_comes_from_the_dictionary():
    """Isin tarafini (satan mi arayan mi) koddaki sozcukler degil islem kaydi belirler; yeni islem kendi sozcugunu getirir."""
    assert side_of("get_service", "satmak") == "supply" and side_of("rent", "kiraya vermek") == "supply"
    assert side_of("rent", "kiralamak") == "demand" and side_of("buy", "almak") == "demand"
    assert side_of("buy", "satın almak") == "demand"          # "sat" gecse de alan taraf
    assert side_of("get_service", "takas etmek") == "demand"
    rows = [(k, {"label": x.label, "side": x.side, "entry": list(x.entry), "flow": x.flow, "side_words": list(x.side_words)})
            for k, x in actions.current().items.items()]
    rows.append(("swap", {"label": "Takas", "side": "supply", "entry": ["chat"], "flow": "listing", "side_words": ["takas"]}))
    actions.set_current(actions.build(rows, "db"))
    try:
        assert side_of("get_service", "takas etmek") == "supply"
    finally:
        actions.set_current(None)


def test_seed_matches_other_dictionaries():
    """Sayfa islemleri modul kaydiyla, gereksinimler 029 ile, sonuclar 030 ile ayni anahtarlari kullanir."""
    items = actions.current().items
    page = {k for k, x in items.items() if "page" in x.entry}
    assert set(modules.page_keys()) <= page
    reqs = json.loads((ROOT / "db/seed/profile_fields.json").read_text(encoding="utf-8"))["requirements"]
    assert {r for x in items.values() for r in x.requirements} <= set(reqs)
    outs = set(re.findall(r"\('([a-z_]+)',\s*'\{\"label\"", (ROOT / "db/migrations/030_outcomes.sql").read_text(encoding="utf-8")))
    assert "gave_up" in outs and {o for x in items.values() for o in (x.outcomes or ())} <= outs
    # her islem uc ilkelden biriyle anlatilir; sohbet yollarinin modele tanimi var
    assert all(s["primitive"] in ("hold", "advance", "ledger") for x in items.values() for s in x.steps)
    assert all(x.hint for x in items.values() if x.route)


def test_new_action_is_data_only():
    """Yeni bir islem: kod degismeden yol olur, modelin istemine girer, plan ve etiket sozlukten gelir."""
    actions.set_current(actions.build(_rows([CILINGIR]), "db"))
    assert journeys.routes()[:2] == ("get_service", "cilingir")
    assert ModelOut.model_validate({"reply": "Tamam", "kind": "cilingir", "goal_summary": "Kapıda kaldım"}).kind == "cilingir"
    system = prompts.converse_system()
    assert "- cilingir: kapida kaldim, kilit acma, anahtar." in system and "<ISLEMLER>" not in system
    assert "| cilingir |" in system and prompts.converse_version().startswith("converse/v54+")
    assert journeys.journey_for("cilingir").key == "get_service"          # metni yok: akisinin metni
    assert journeys.kind_label("cilingir") == "Çilingir çağırmak"
    assert journeys.is_local("cilingir") and not actions.is_typed("cilingir")
    steps = jobs.plan_steps("pick_providers", 0, 0, "cilingir")
    assert "çilingirlerden teklif iste" in steps[3]["label"]
    assert actions.outcomes_for("cilingir") == {"agreed_offline", "gave_up"}
    # ana ekrandaki "Ne yapalim?" fiillerine de kendiliginden girer (sozluk sirasiyla); sayfadan acilan girmez
    starts = [x["key"] for x in actions.starts()]
    assert starts[:2] == ["get_service", "cilingir"] and "order" not in starts and "offer_booking" not in starts


def test_archived_action_leaves_routes_and_prompt():
    actions.set_current(actions.build(_rows(drop=("buy",)), "db"))
    assert "buy" not in journeys.routes() and "- buy:" not in prompts.converse_system()
    with pytest.raises(ValueError):
        ModelOut.model_validate({"reply": "Tamam", "kind": "buy", "goal_summary": "Telefon"})
    # hic talep yolu kalmazsa tohum yollari kullanilir (sistem yolsuz kalmaz)
    actions.set_current(actions.build([], "db"))
    assert journeys.routes() == actions.SEED_ROUTES


def test_broken_rows_are_skipped():
    assert actions.make("x", {"label": "a", "side": "both", "entry": ["chat"]}) is None
    assert actions.make("x", {"label": "a", "side": "demand", "entry": ["chat"], "flow": "teleport"}) is None
    assert actions.make("x", {"side": "demand"}) is None


# ---------------------------------------------------------------------------
# Uctan uca: sozluk veritabanindan yuklenir; yonetici acar/kapatir; sonuc karti isleme gore suzulur
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_actions_from_db_and_admin(client):  # noqa: F811
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.action_check(text, jsonb)')").fetchone()[0]:
            pytest.skip("031_actions.sql yuklu degil")
        prev = c.execute("SELECT status, visibility FROM core.nodes WHERE owner_id IS NULL AND kind = 'action'"
                         " AND name = 'rent'").fetchone()
    try:
        async with app.main.anon_tx() as conn:
            s = await actions.refresh(conn)
        assert s.source == "db" and journeys.routes() == actions.SEED_ROUTES
        cl = await _guest(client)
        assert (await cl.post("/v1/admin/actions/rent", json={"action": "archive"})).status_code == 403
        r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})
        assert r.status_code == 200, r.text
        iid = r.json()["intent_id"]
        with psycopg.connect(ADMIN, autocommit=True) as c:
            me = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
            c.execute("SELECT core.admin_grant(%s, '{catalog}')", (me,))
        v = (await cl.get("/v1/admin")).json()
        assert {"get_service", "order", "rent"} <= {x["key"] for x in v["actions"]}
        assert next(x for x in v["actions"] if x["key"] == "order")["risk"] == "money"
        assert (await cl.post("/v1/admin/actions/rent", json={"action": "archive"})).status_code == 200
        assert (await cl.post("/v1/admin/actions/yok_boyle", json={"action": "archive"})).status_code == 404
        async with app.main.anon_tx() as conn:
            await actions.refresh(conn)
        assert "rent" not in journeys.routes()
        # sonuc karti: hizmet isinde dort sonuc (teklif secimi karsilastirmada)
        card = (await cl.get(f"/v1/jobs/{iid}/outcome")).json()["card"]
        opts = {o["id"] for c in card["components"] if c["type"] == "single_select" for o in c["options"]}
        assert opts == {"agreed_platform", "agreed_offline", "not_found", "gave_up"}
        # isletme sayfasi isinde yalniz "Vazgectim"; bekci izinsiz sonucu reddeder
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("UPDATE core.intents SET kind = 'offer_booking' WHERE id = %s", (iid,))
        card = (await cl.get(f"/v1/jobs/{iid}/outcome")).json()["card"]
        opts = {o["id"] for c in card["components"] if c["type"] == "single_select" for o in c["options"]}
        assert opts == {"gave_up"}
        r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "action": "confirm",
                                                     "answers": {"outcome": {"value": "agreed_offline"}}})
        assert r.status_code == 422, r.text
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("UPDATE core.nodes SET status = %s, visibility = %s WHERE owner_id IS NULL AND kind = 'action'"
                      " AND name = 'rent'", prev)
        actions.set_current(None)
