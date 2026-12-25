"""Ilan sahnesi uctan uca (088): yayin siraya koyar, gorev bir kez uretir, ayni turdeki ilanlar ayni sahneyi gosterir."""
import json

import httpx
import psycopg
import pytest

from app.llm import client as llm
from app.llm.base import LLMError, LLMResult
from app.scenes import prompts, worker
from tests.test_flow_db import ADMIN, _guest, _to_pick
from tests.test_flow_db import client  # noqa: F401
from tests.test_listing_fee_db import _q
from tests.test_scenes import MOVE, STILL

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


class Artist:
    """Sahneyi cizen ve resme bakan model; `sees` sirayla her bakista ne dedigi (net / evet / hayir / hata)."""
    name, tier = "artist", 3

    def __init__(self, *sees):
        self.sees, self.asked = list(sees), []

    async def complete_json(self, system, user, *, purpose, image=None, **_):
        assert purpose == "scene"
        self.asked.append((system, user))
        if system == prompts.DRAW:
            out = STILL
        elif system == prompts.MOVE:
            out = MOVE
        else:
            assert image.startswith(b"\x89PNG")
            what = self.sees.pop(0)
            if what == "hata":
                raise LLMError("yok")
            assert "Otomobil" in user
            out = {"gordugum": "araba", "kusur": "yok", "alet": True, "nesne": True, "uygunsuz": False,
                   "puan": {"net": 5, "evet": 4}.get(what, 3)}
        return LLMResult(text=json.dumps(out), provider="artist", model="artist")


@pytest.fixture(autouse=True)
def fresh():
    if not _q("SELECT to_regclass('core.scenes') IS NOT NULL")[0][0]:
        pytest.skip("088_scenes.sql yuklu degil")
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.nodes SET status = 'archived' WHERE kind = 'listing' AND status = 'active'")
        c.execute("DELETE FROM core.scenes")


async def _publish(cl) -> str:
    cl.cookies.clear()
    await _guest(cl)
    iid = await _to_pick(cl, "Arabamı satmak istiyorum")
    with psycopg.connect(ADMIN, autocommit=True) as c:   # yedek saglayici tur baglamaz
        c.execute("UPDATE core.intents SET constraints = constraints || '{\"type\": \"otomobil\"}' WHERE id = %s", (iid,))
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return _q("SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s", iid)[0][0]


async def _head(cl, lid) -> dict:
    x = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    return next(b for b in x["screen"]["head"] if b["type"] == "header")   # sahibinde once "Talebini yönet" gelir


def _rows():
    return _q("SELECT status, tries FROM core.scenes")


async def test_made_once_and_shared_by_the_type(client):  # noqa: F811
    lid = await _publish(client)
    assert _rows() == [("pending", 0)]
    h = await _head(client, lid)
    assert h["sign"] and "scene" not in h                          # hazir olana kadar duz tabela
    assert await worker.run() == {} and _rows() == [("pending", 0)]    # model kapali: dokunulmaz
    llm.set_provider(a := Artist("net", "evet"))
    assert await worker.run() == {"ready": 1} and len(a.asked) == 4
    said = str(a.asked)
    assert "Otomobil" in said and "Arabam" not in said               # ilanin metni gitmez
    sid = (await _head(client, lid))["scene"]
    r = await client.get(f"/sahne/{sid}.svg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/svg+xml" and "<animate" in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert "<animate" not in (await client.get(f"/sahne/{sid}.svg?duran=1")).text
    assert f"/sahne/{sid}.svg" in (await client.get(f"/is/{lid}", headers={"accept": "text/html"}, follow_redirects=True)).text
    # ayni turde ikinci ilan: yeni uretim yok, ayni sahne
    llm.set_provider(None)
    other = await _publish(client)
    llm.set_provider(Artist())
    assert await worker.run() == {} and (await _head(client, other))["scene"] == sid
    # her cagri kayitta
    assert _q("SELECT count(*) FROM core.llm_calls WHERE purpose = 'scene' AND provider = 'artist'")[0][0] >= 3
    # kapatilan sahne ilandan ve adresinden kalkar
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.scenes SET status = 'failed' WHERE id = %s", (sid,))
    assert "scene" not in await _head(client, lid) and (await client.get(f"/sahne/{sid}.svg")).status_code == 404


async def test_unrecognised_scene_is_drawn_again_later(client):  # noqa: F811
    lid = await _publish(client)
    llm.set_provider(a := Artist("evet", "hayir", "hayir", "hayir"))      # tek iyi bakis yetmez
    assert await worker.run() == {"pending": 1} and len(a.asked) == 10
    assert "Önceki denemen yeterince net değildi" in a.asked[4][1]
    assert "scene" not in await _head(client, lid) and await worker.run() == {}   # yarim saat bekler

    def later():
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("UPDATE core.scenes SET locked_at = now() - interval '31 minutes'")
    later()
    llm.set_provider(Artist("hayir", "hayir", "hayir"))
    assert await worker.run() == {"pending": 1}
    later()
    llm.set_provider(Artist("hayir", "hayir", "hayir"))
    assert await worker.run() == {"failed": 1} and _rows() == [("failed", 3)]     # ucuncude kapanir
    later()
    assert await worker.run() == {} and "scene" not in await _head(client, lid)


async def test_model_error_waits_and_daily_cap_stops(client, monkeypatch):  # noqa: F811
    from app.config import get_settings

    await _publish(client)
    llm.set_provider(Artist("hata", "net", "net"))
    assert await worker.run() == {"pending": 1} and _rows() == [("pending", 1)]
    assert await worker.run() == {}                                  # yarim saat beklemeden yeniden denenmez
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.scenes SET locked_at = now() - interval '31 minutes'")
    monkeypatch.setattr(get_settings(), "scene_daily_max", 1)
    assert await worker.run() == {}                                  # tavan doldu
    monkeypatch.setattr(get_settings(), "scene_daily_max", 40)
    assert await worker.run() == {"ready": 1}


async def test_dull_picture_is_not_published(client):  # noqa: F811
    await _publish(client)
    llm.set_provider(a := Artist(*["evet"] * 6))                     # uc cizim de 4+4
    assert await worker.run() == {"pending": 1} and not a.sees
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.scenes SET locked_at = now() - interval '31 minutes'")
    llm.set_provider(a := Artist("evet", "evet", "hayir", "net", "evet"))     # 8, gecmedi, 9
    assert await worker.run() == {"ready": 1} and not a.sees


async def test_owners_daily_share_does_not_close_a_scene(client, monkeypatch):  # noqa: F811
    from app.config import get_settings

    await _publish(client)
    monkeypatch.setattr(get_settings(), "background_daily_llm_calls", 0)     # sahibin arka plan payi bitmis
    llm.set_provider(Artist("net", "net"))
    assert await worker.run() == {"ready": 1}


async def test_app_role_cannot_touch_the_table(client):  # noqa: F811
    from app.db.pool import anon_tx

    for q in ("SELECT 1 FROM core.scenes", "SELECT core.scene_want('{}')"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with anon_tx() as conn:
                await conn.execute(q)


async def test_missing_scene_address(client: httpx.AsyncClient):  # noqa: F811
    assert (await client.get("/sahne/0190aaaa-0000-4000-8000-000000000001.svg")).status_code == 404
