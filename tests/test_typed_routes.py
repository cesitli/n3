"""Tur her iste (036): satis, alim, kiralama ve ilan islerine de tur baglanir; tur yalniz gecerli oldugu
islemlerde kullanilir (hizmet turu satisa baglanmaz)."""
import psycopg
import pytest

from app import actions, catalog
from app.agent.typebuild import routes_for
from app.places.trades import trade_for
from tests.test_catalog import _seed_rows
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401  (ortak fikstur)

db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL yok")


def test_typed_actions_come_from_dictionary():
    assert set(actions.typed_routes()) == {"get_service", "booking", "buy", "rent", "sell_asset", "auction", "reverse_auction", "create_listing"}
    assert catalog.SERVICE_ROUTES == {"get_service", "booking"}     # routes alani olmayan eski tur kayitlari


def test_new_type_routes():
    assert routes_for("get_service") is None and routes_for("booking") is None   # hizmet turu eski bicimde
    assert routes_for("sell_asset") == ["sell_asset", "create_listing", "buy", "rent"]
    assert routes_for("plan_event") is None and routes_for(None) is None


def test_service_type_not_bound_to_a_sale():
    t = trade_for("Kombim arızalı, tamir lazım", "get_service")
    assert t is not None and "sell_asset" not in t.routes
    assert trade_for("Kombimi satmak istiyorum", "sell_asset") is None or \
        "sell_asset" in trade_for("Kombimi satmak istiyorum", "sell_asset").routes
    rows = _seed_rows()
    rows["type"].append(("cep_telefonu_t", {"label": "Cep telefonu", "words": ["telefon"], "tier": "shared",
                                            "routes": ["sell_asset", "create_listing", "buy", "rent"]}))
    old = catalog.current()
    catalog.set_current(catalog.build(rows, "db"))
    try:
        assert trade_for("Telefonumu satıyorum", "sell_asset").key == "cep_telefonu_t"
        assert trade_for("Telefon almak istiyorum", "buy").key == "cep_telefonu_t"
        g = trade_for("Telefonum bozuldu tamir lazım", "get_service")
        assert g is None or g.key != "cep_telefonu_t"
    finally:
        catalog.set_current(old)


@db
async def test_sale_job_gets_a_type_valid_for_goods(client):
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "Arabamı satıp ev alacağım"})
    assert r.status_code == 200, r.text
    sell = r.json()["intent_id"]
    with psycopg.connect(ADMIN) as c:
        kind, tkey = c.execute("SELECT kind, constraints ->> 'type' FROM core.intents WHERE id = %s", (sell,)).fetchone()
        assert kind == "sell_asset" and tkey
        routes = c.execute("SELECT attributes -> 'routes' FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' "
                           "AND name = %s", (tkey,)).fetchone()[0]
        assert "sell_asset" in routes and "buy" in routes and "get_service" not in routes
        # cekirdek: tur yalniz sozlukte etkin ve tur baglanan islemlerde gecerli olabilir
        c.execute("SELECT set_config('app.owner_id', owner_id::text, false) FROM core.intents WHERE id = %s", (sell,))
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            c.execute("SELECT core.type_create('deneme_tur', %s)",
                      ('{"label": "Deneme", "routes": ["plan_event"]}',))
