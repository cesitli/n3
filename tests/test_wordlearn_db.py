"""Sozden ogrenme (125): sonuclanan islerin sozcukleri baskasina ipucu olur, kisisel bilgi tasimaz."""
import json

import psycopg
import pytest
from psycopg.rows import dict_row

from app.agent import wordlearn
from app.llm.base import LLMError
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401

SOZ = "Dış cephe akıtıyor"      # kurallarin bilmedigi anlatim


def test_sozcuklerden_kisi_ve_yer_ayiklanir():
    got = wordlearn.words("Ben Ayşe, Samsun Atakum'da 0532 111 22 33, Mehmet Usta klimamı bozdu www.ornek.com", {"Zeynep"})
    assert "klima" in got and not {"ayse", "samsu", "ataku", "mehme", "ornek"} & set(got)
    assert wordlearn.words("Zeynep'in dolabı", {"Zeynep"}) == ["dolab"]
    assert wordlearn.words("şeker hastasıyım, ilaç lazım") == []      # ozel nitelikli anlatim hic ogretmez


pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


class Bozuk:
    name, tier = "bozuk", 3

    async def complete_json(self, system, user, *, purpose, **kw):
        raise LLMError("yanit yok")


@pytest.fixture
def db(monkeypatch):
    from app.llm import client as llm

    with psycopg.connect(ADMIN, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM core.word_use")
        c.execute("DELETE FROM core.word_learned")
        monkeypatch.setattr(llm, "_provider", Bozuk())
        yield c
        c.execute("DELETE FROM core.word_learned")


async def _ac(cl, soz=SOZ) -> str:
    r = await cl.post("/v1/chat", json={"message": soz})
    assert r.status_code == 200, r.text
    return r.json()["intent_id"]


def _bitir(db, iid, sonuc="agreed_offline", islem="get_service", tur="boya"):
    db.execute("UPDATE core.intents SET kind = %s, constraints = constraints || %s WHERE id = %s", (islem, json.dumps({"type": tur}), iid))
    db.execute("UPDATE core.intents SET state = 'closed', phase = 'done', closed_at = now(), result = %s WHERE id = %s",
               (json.dumps({"outcome": sonuc}), iid))


def _kisi(db, soz="cephe"):
    r = db.execute("SELECT n FROM core.word_learned WHERE word = %s AND action = 'get_service' AND type = 'boya'", (soz,)).fetchone()
    return r["n"] if r else 0


def _zemin(db):
    """Baska turden sonuclanmis isler: ogrenilen sozcuk ise ozgu mu, genel mi anlasilsin."""
    db.execute("""INSERT INTO core.word_learned VALUES ('', 'buy', '*', 20), ('', 'buy', 'telefon', 20),
                  ('istiy', 'buy', '*', 20), ('istiy', 'buy', 'telefon', 20),
                  ('istiy', 'get_service', '*', 5), ('istiy', 'get_service', 'boya', 5)""")


async def _herkes(cl, db, n, **kw):
    from app import ratelimit

    for _ in range(n):
        ratelimit.reset()
        await _guest(cl)
        _bitir(db, await _ac(cl), **kw)


async def test_bes_kisinin_sonucu_yeni_kisiye_yol_gosterir(client, db, monkeypatch):
    from app.llm import client as llm

    _zemin(db)
    await _herkes(client, db, 4)
    await _guest(client)
    iid = await _ac(client)                      # dort kisi yetmez: yol bilinmiyor, sorulur
    assert db.execute("SELECT kind FROM core.intents WHERE id = %s", (iid,)).fetchone()["kind"] == "unknown"
    _bitir(db, iid)
    await _guest(client)
    row = db.execute("SELECT kind, constraints ->> 'type' AS t FROM core.intents WHERE id = %s", (await _ac(client),)).fetchone()
    assert (row["kind"], row["t"]) == ("get_service", "boya")      # model yokken de anlasildi

    gorulen = []

    class Dinleyen(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            if purpose == "converse":
                gorulen.append(json.loads(user.split("\n\nOnceki")[0]))
            return await super().complete_json(system, user, purpose=purpose, **kw)

    monkeypatch.setattr(llm, "_provider", Dinleyen())
    await _guest(client)
    await client.post("/v1/chat", json={"message": SOZ})
    assert gorulen[0]["ogrenilen"][0]["niyet"] == "get_service" and gorulen[0]["ogrenilen"][0]["kisi"] == 5
    await _guest(client)
    await client.post("/v1/chat", json={"message": "telefon almak istiyorum"})
    assert "ogrenilen" not in gorulen[-1]        # "istiyorum" her iste gecer, bir sey soylemez


async def test_ayni_kisi_bir_kez_sayilir_yarim_kalan_is_ogretmez(client, db):
    await _guest(client)
    _bitir(db, await _ac(client))
    _bitir(db, await _ac(client, "Dış cephe yine akıtıyor"))
    assert _kisi(db) == 1
    await _guest(client)
    _bitir(db, await _ac(client), sonuc="gave_up")
    assert _kisi(db) == 1


async def test_silinen_sohbetin_sozcukleri_gider_ortak_sayi_kalir(client, db):
    await _guest(client)
    iid = await _ac(client)
    _bitir(db, iid)
    var = "SELECT count(*) AS n FROM core.word_use WHERE intent_id = %s"
    assert db.execute(var, (iid,)).fetchone()["n"] > 1
    db.execute("UPDATE core.intents SET constraints = constraints || '{\"talk_erased_at\": \"2026-12-28\"}' WHERE id = %s", (iid,))
    assert db.execute(var, (iid,)).fetchone()["n"] == 0 and _kisi(db) == 1
    cols = {r["column_name"] for r in db.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'word_learned'")}
    assert cols == {"word", "action", "type", "n"}      # kisi, is ve zaman tutulmaz


async def test_ogrenmeye_katilmayan_ve_hassas_is_yazilmaz(client, db):
    await _guest(client)
    iid = await _ac(client)
    db.execute("DELETE FROM core.word_use")
    db.execute("""UPDATE core.nodes p SET attributes = p.attributes || '{"dataset_opt_out": true}'
                    FROM core.intents i WHERE i.id = %s AND p.id = i.owner_id""", (iid,))
    iid = await _ac(client, "Dış cephe gene akıtıyor")
    assert db.execute("SELECT count(*) AS n FROM core.word_use").fetchone()["n"] == 0
    _bitir(db, iid)
    assert _kisi(db) == 0
