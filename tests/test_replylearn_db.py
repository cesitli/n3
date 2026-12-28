"""Sohbet yanitlarindan ogrenme (125): iyi giden yanit modele ornek olur, kisiye ozel olan yazilmaz."""
import json

import psycopg
import pytest
from psycopg.rows import dict_row

from app.agent import replylearn
from app.llm.base import LLMResult
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401

IYI = "Selam! Günün nasıl geçiyor?"


def test_kisiye_ozel_yanit_ogrenilmez():
    assert replylearn.general("Selam", IYI, [])
    assert replylearn.general("Canım çok sıkkın", "Canının sıkılmasına üzüldüm, ne oldu?", ["başka bir konu"])
    gecmis = ["bu hafta taşınıyoruz", "Salon boyası"]
    assert not replylearn.general("Selam", "Selam! Taşınma nasıl gitti?", gecmis)
    assert not replylearn.general("Selam", "Selam! Boyacıdan haber var mı?", gecmis)
    assert not replylearn.general("Selam", "Selam Ayşe Hanım, hoş geldin!", [])
    assert not replylearn.general("Selam", "Selam Zeynep!", [], {"Zeynep"})


pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


class Sohbet(FakeProvider):
    """Her sohbete ayni yaniti verir, gordugu baglami tutar."""
    def __init__(self, yanit=IYI):
        self.yanit, self.gorulen = yanit, []

    async def complete_json(self, system, user, *, purpose, **kw):
        if purpose != "converse":
            return await super().complete_json(system, user, purpose=purpose, **kw)
        self.gorulen.append(json.loads(user.split("\n\nOnceki")[0]))
        return LLMResult(provider="deneme", model="deneme",
                         text=json.dumps({"reply": self.yanit, "kind": "smalltalk", "suggestions": ["İyiyim, sen nasılsın?"]}))


@pytest.fixture
def db():
    with psycopg.connect(ADMIN, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM core.reply_pool")
        c.execute("DELETE FROM core.reply_votes")
        yield c
        c.execute("DELETE FROM core.reply_pool")


@pytest.fixture
def model(client, monkeypatch):  # noqa: F811
    from app.llm import client as llm

    p = Sohbet()
    monkeypatch.setattr(llm, "_provider", p)
    return p


async def _yaz(cl, *mesajlar):
    from app import ratelimit

    ratelimit.reset()
    for i, m in enumerate(mesajlar):
        r = await cl.post("/v1/chat", json={"message": m, "talk": i})
        assert r.status_code == 200, r.text
    return r.json()


def _iyi(db):
    return db.execute("SELECT coalesce(sum(good), 0) AS n FROM core.reply_pool").fetchone()["n"]


async def test_suren_sohbetin_yaniti_baskasina_ornek_olur_hazir_verilmez(client, db, model):
    for n in range(4):
        await _guest(client)
        await _yaz(client, "Selam", "İyiyim, sen nasılsın?")
    assert _iyi(db) == 4
    await _guest(client)
    await _yaz(client, "Selam")                         # surdurmedi: sayilmaz
    assert _iyi(db) == 4 and "iyi_giden_yanitlar" not in model.gorulen[-1]
    await _yaz(client, "Selam", "İyiyim, sen nasılsın?")
    await _guest(client)
    model.yanit = "Merhaba, buradayım."
    out = await _yaz(client, "Selam")
    assert model.gorulen[-1]["iyi_giden_yanitlar"] == [IYI]
    assert out["reply"] == "Merhaba, buradayım."        # yaniti model kurdu, ornek verilmedi


async def test_begenilmeyen_ve_ayni_kisinin_yinelenen_sohbeti_sayilmaz(client, db, model):
    await _guest(client)
    await _yaz(client, "Selam", "hayır yanlış anladın")
    assert _iyi(db) == 0
    await _guest(client)
    await _yaz(client, "Selam", "Selam")                # ayni seyi yineledi
    assert _iyi(db) == 0
    await _guest(client)
    await _yaz(client, "Selam", "İyiyim")
    await _yaz(client, "Selam", "İyiyim")
    assert _iyi(db) == 1


async def test_gecmisine_deginen_yanit_yazilmaz_silince_oy_gider(client, db, model):
    await _guest(client)
    await _yaz(client, "Bu hafta taşınıyoruz")
    db.execute("DELETE FROM core.reply_pool")
    model.yanit = "Selam! Taşınma işi nasıl gitti?"
    await _yaz(client, "Selam", "İyi gitti")
    assert _iyi(db) == 0
    model.yanit = IYI
    await _guest(client)
    await _yaz(client, "Selam", "İyiyim")
    v = db.execute("SELECT owner_id FROM core.reply_votes").fetchone()
    db.execute("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
                  VALUES (%s, 'user', 'app', 'internal', 'chat_erased', '{}')""", (v["owner_id"],))
    assert db.execute("SELECT count(*) AS n FROM core.reply_votes WHERE owner_id = %s", (v["owner_id"],)).fetchone()["n"] == 0
    assert _iyi(db) == 1                                # yanit kimseye bagli degil
