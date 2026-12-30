"""Ana ekranin denklemi kisiye ve role gore (135): once kendi isleri, sonra ayni roldekiler, sonra modelin onerisi."""
import json
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app import equation
from app.llm import client as llm
from app.llm.base import LLMResult
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401

pytestmark = pytest.mark.skipif(not os.getenv("N3_TEST_ADMIN_URL"), reason="N3_TEST_ADMIN_URL yok")


async def _ben(cl):
    """Oturumun sahibi: actigi ilk isten; o is silinir, siralamaya karismaz."""
    iid = (await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})).json()["intent_id"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        return c.execute("UPDATE core.intents SET constraints = constraints || '{\"erased\": true}' WHERE id = %s RETURNING owner_id", (iid,)).fetchone()[0]


def _rol(c, o, key: str, label: str, sensitive: bool = False):
    r = c.execute("INSERT INTO core.nodes (owner_id, kind, name, attributes, source) VALUES (%s, 'role', %s, %s, 'test') RETURNING id",
                  (o, key, Jsonb({"label": label, "sensitive": sensitive}))).fetchone()[0]
    return c.execute("INSERT INTO core.edges (owner_id, source_id, target_id, role, status) VALUES (%s, %s, %s, 'holds_role', 'active') RETURNING id",
                     (o, o, r)).fetchone()[0]


def _is(c, o, edge, tur: str, islem: str, **cons):
    c.execute("""INSERT INTO core.intents (owner_id, role_edge_id, kind, goal_summary, constraints, ttl_expires_at)
                 VALUES (%s, %s, %s, 'deneme', %s, now() + interval '1 day')""", (o, edge, islem, Jsonb({"type": tur, **cons})))


def _kisiler(n: int, key: str, tur: str, islem: str, *, sensitive: bool = False, **cons):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        for _ in range(n):
            o = uuid4()
            c.execute("INSERT INTO core.nodes (id, owner_id, kind, name, source) VALUES (%s, %s, 'person', 'Test', 'system')", (o, o))
            _is(c, o, _rol(c, o, key, key, sensitive), tur, islem, **cons)


class Model(FakeProvider):
    def __init__(self, isler):
        super().__init__()
        self.isler, self.gelen = isler, []

    async def complete_json(self, system, user, *, purpose, **kw):
        if purpose != "equation":
            return await super().complete_json(system, user, purpose=purpose, **kw)
        self.gelen.append(json.loads(user))
        return LLMResult(text=json.dumps({"isler": self.isler}), provider=self.name, model="d")


async def test_satirlar_kisinin_isinden_kullanimdan_ve_modelden_gelir(client):  # noqa: F811
    await _guest(client)
    d = (await client.get("/v1/equation")).json()
    adi = {x["key"]: x["label"] for x in d["all_types"]} | {x["key"]: x["label"] for x in d["journeys"]}
    (a, ja), (b, jb), (e, je) = [(x["key"], x["journeys"][0]) for x in d["all_types"] if x["journeys"]][:3]
    n = uuid4().hex[:6]
    rol, gizli = f"balikci_{n}", f"dernek_{n}"
    _kisiler(5, rol, b, jb)
    _kisiler(4, rol, e, je)                                       # esik alti: gorunmez
    _kisiler(5, gizli, b, jb, sensitive=True)                     # hassas rol sayilmaz
    _kisiler(5, f"ozel_{n}", b, jb, sensitive_flag=True)          # hassas is sayilmaz
    o = await _ben(client)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        rows = {(r[0], r[1], r[2]): r[3] for r in c.execute("SELECT * FROM core.equation_use()")}
        assert rows[(rol, b, jb)] == 5 and not [k for k in rows if k[0] in (gizli, f"ozel_{n}")] and (rol, e, je) not in rows
        c.execute("SET ROLE n3_admin")
        edge = _rol(c, o, rol, "Balıkçı")
        _rol(c, o, gizli, "Dernek", True)
        _is(c, o, edge, a, ja)
        _is(c, o, edge, "olmayan_tur", ja)                        # sozlukten kalkmis tur gelmez
    equation.forget()
    ozgur = d["free"][0]
    llm.set_provider(m := Model([{"tur": adi[e], "islem": adi[ozgur]}, {"tur": adi[a], "islem": adi[ja]}, {"tur": "Uçan halı", "islem": adi[ja]},
                                 {"tur": adi[e], "islem": "Işınlamak"}, "bozuk"]))
    try:
        await equation._renew_use()
        r = (await client.get("/v1/equation/live", params={"rol": rol})).json()
        assert r["more"] and not m.gelen                          # ekran modeli beklemez
        assert [(p["type"], p["journey"], p["by"]) for p in r["pairs"]] == [(a, ja, "own"), (b, jb, "people")]
        r = (await client.get("/v1/equation/live", params={"rol": rol, "sor": True})).json()
        assert "more" not in r and (r["pairs"][-1]["type"], r["pairs"][-1]["journey"], r["pairs"][-1]["by"]) == (e, ozgur, "model") and len(r["pairs"]) == 3
        assert m.gelen[0]["rol"] == "Balıkçı" and set(m.gelen[0]) == {"rol", "meslek", "ay", "turler", "her_turde"}   # isleri gitmez
        r = (await client.get("/v1/equation/live", params={"rol": rol, "sor": True})).json()
        assert len(m.gelen) == 1 and len(r["pairs"]) == 3         # cevap saklidir
        r = (await client.get("/v1/equation/live", params={"rol": gizli, "sor": True})).json()
        assert len(m.gelen) == 1 and "more" not in r              # hassas rol modele gitmez
        ad = next(k["label"] for s in d["roles"] for k in s["kids"])
        await client.get("/v1/equation/live", params={"ad": ad, "sor": True})
        await client.get("/v1/equation/live", params={"ad": "Uydurma rol " + n, "sor": True})
        assert m.gelen[1]["rol"] == ad and all("Uydurma" not in x["rol"] for x in m.gelen)      # yalniz sozlukteki ad sorulur
    finally:
        llm.set_provider(None)
        equation.forget()


async def test_kurulan_sayfa_yeniden_onerilmez(client):  # noqa: F811
    await _guest(client)
    d = (await client.get("/v1/equation")).json()
    tur = d["all_types"][0]["key"]
    from app import actions
    sayfa = next(k for k in d["free"] if actions.get(k).flow == "page_setup")
    diger = next(k for k in d["free"] if k != sayfa)
    o = await _ben(client)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        _is(c, o, None, tur, sayfa)
        _is(c, o, None, tur, diger)
    r = (await client.get("/v1/equation/live", params={"rol": "personal"})).json()
    assert diger in {p["journey"] for p in r["pairs"]} and sayfa not in {p["journey"] for p in r["pairs"]}
