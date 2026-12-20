"""Veri setinde kume ayrimi ve yonetim sayaci (052), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Her ornegin kumesi kimliginden kalici olarak belirlenir; yonetici yalniz sayilari gorur, ornek metni gormez.
"""
import json

import psycopg

from tests.test_auth_db import _account
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_orgs_db import _person, _q
from tests.test_phone_db import client  # noqa: F401,F811
from tests.test_phone_db import pytestmark  # noqa: F401


async def test_learning_split_and_admin_counts(client):
    cl = client
    sample = {"v": 1, "scope": "job", "kind": "get_service", "state": "closed",
              "dialog": [{"r": "u", "t": "052 deneme: kombi bakımı"}]}
    ids = [r[0] for r in _q("INSERT INTO core.learning_samples (month, sample) SELECT date_trunc('month', now())::date,"
                            " %s::jsonb FROM generate_series(1, 400) RETURNING id", json.dumps(sample))]
    try:
        rows = _q("SELECT split, count(*) FROM core.learning_samples WHERE id = ANY(%s) GROUP BY split", ids)
        got = dict(rows)
        assert set(got) == {"train", "eval"} and 10 <= got["eval"] <= 80     # yaklasik %10
        try:   # kume sonradan degistirilemez (hesaplanan sutun)
            _q("UPDATE core.learning_samples SET split = 'eval' WHERE id = %s", ids[0])
            raise AssertionError("split guncellenebildi")
        except psycopg.errors.GeneratedAlways:
            pass

        await _account(cl)
        me = await _person(cl)
        assert (await cl.get("/v1/admin")).status_code == 403              # yonetici degil
        _q("SELECT core.admin_grant(%s, '{trust}')", me)
        assert "learning" not in (await cl.get("/v1/admin")).json()        # guven yoneticisi gormez
        _q("SELECT core.admin_grant(%s, '{catalog}')", me)
        L = (await cl.get("/v1/admin")).json()["learning"]
        assert L["samples"] >= 400 and L["train"] + L["eval"] == L["samples"] and L["confirmed"] >= 400
        assert any(k["kind"] == "get_service" for k in L["kinds"]) and "052 deneme" not in json.dumps(L)
    finally:
        _q("DELETE FROM core.learning_samples WHERE id = ANY(%s)", ids)
