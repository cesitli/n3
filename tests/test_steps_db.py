"""Adimli is (137): hicbir kaliba uymayan ihtiyac adim adim yurur; sistem kendi payini yapar, kisi ve baskalari kendi adimlarini."""
import json

import psycopg
import pytest

from app.agent import steps
from app.agent.prompts import steps_system
from app.llm import client as llm
from app.llm.base import LLMResult
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401

SOZ = "Babam emekli oldu, evde çok sıkılıyor"


def test_bozuk_adim_oburlerini_dusurmez():
    p = steps.PlanOut.model_validate({"reply": "x", "adimlar": [{"ne": "Dilekçe yaz", "kim": "sistem", "oku": [{"kaynak": "kanun"}, {"kaynak": "uydurma"}], "son_gun": "yarın"},
                                                                {"nasil": "adı yok"}, "çöp"], "bitti": ["1", 2], "eksik": [None, "Kuruma başvuru göndermek"]})
    assert [s.ne for s in p.adimlar] == ["Dilekçe yaz"] and p.adimlar[0].oku == [{"kaynak": "kanun"}] and p.adimlar[0].son_gun is None
    assert p.bitti == [2] and p.eksik == ["Kuruma başvuru göndermek"]


def test_istem_yollari_sozlukten_alir():
    s = steps_system()
    assert "<YOLLAR>" not in s and "<KAYNAKLAR>" not in s and "get_service" in s and "solve (" not in s


pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _q(sql, *a):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else None


async def _start(client):
    await _guest(client)
    r = (await client.post("/v1/chat", json={"message": SOZ})).json()
    iid = r["intent_id"]
    j = (await client.get(f"/v1/jobs/{iid}")).json()
    assert j["phase"] == "steps" and not j["listed"]
    return iid, f"/v1/jobs/{iid}/steps"


async def _op(client, url, op, step=None, code=200, **kw):
    r = await client.post(url, json={"op": op, **({"step": step} if step else {}), **kw})
    assert r.status_code == code, r.text
    return r.json()


async def test_ihtiyactan_sonuca(client):  # noqa: F811
    iid, url = await _start(client)
    assert (await client.get(url)).json()["planned"] is False
    v = await _op(client, url, "plan")
    yaz, sec, tak = v["items"]
    assert [x["who"] for x in v["items"]] == ["system", "me", "other"] and v["run"] == yaz["id"]
    assert sec["waits"] == [yaz["what"]] and not sec["ops"]
    await _op(client, url, "done", sec["id"], code=409)                       # sirasi gelmedi
    assert (await _op(client, url, "plan"))["items"][0]["id"] == yaz["id"]     # ikinci sekme ayni plani gorur

    v = await _op(client, url, "run", yaz["id"])                               # sistem kendi payini yapar
    assert v["items"][0]["state"] == "done" and "Bahçe" in v["items"][0]["result"] and v["run"] is None
    row = next(x for x in (await client.get("/v1/jobs")).json()["jobs"] if x["intent_id"] == iid)
    assert row["your_turn"]
    v = await _op(client, url, "done", sec["id"])
    assert v["items"][2]["ready"]

    r = await client.post(url, json={"op": "start", "step": tak["id"]})        # usta yalniz bir adim: kendi isi acilir
    child = r.json()["opened"]["intent_id"]
    assert (await client.get(f"/v1/jobs/{child}")).json()["parent"]["intent_id"] == iid
    await _op(client, url, "met", code=409)
    _q("""UPDATE core.intents SET state = 'closed', phase = 'closed', result = '{"label": "Anlaştık", "matched": true}' WHERE id = %s""", child)
    v = (await client.get(url)).json()
    assert v["items"][2]["state"] == "done" and v["done"]                      # o isin sonucu adimi bitirir

    v = await _op(client, url, "met")
    assert v["closed"]
    j = (await client.get(f"/v1/jobs/{iid}")).json()
    assert j["closed"] and j["result"]["matched"]


async def test_olmayan_adimin_yerine_baska_yol(client):  # noqa: F811
    iid, url = await _start(client)
    v = await _op(client, url, "plan")
    await _op(client, url, "run", v["items"][0]["id"])
    v = await _op(client, url, "failed", v["items"][1]["id"])
    states = {x["what"]: x["state"] for x in v["items"]}
    assert states["Listeden birini seç"] == "failed" and states["Başka bir yol dene"] == "todo"
    assert states["Uygun seçenekleri listele"] == "done"                       # bitmis adim yeniden baslamaz


async def test_sohbet_adimlari_degistirir_ilgisiz_soz_degistirmez(client):  # noqa: F811
    iid, url = await _start(client)
    await _op(client, url, "plan")
    r = (await client.post("/v1/chat", json={"message": "Bir de yürüyüş grubu ekle", "intent_id": iid})).json()
    assert r["reply"] == "Adımları yeniledim." and len((await client.get(url)).json()["items"]) == 4
    await client.post("/v1/chat", json={"message": "hava nasıl", "intent_id": iid})
    assert len((await client.get(url)).json()["items"]) == 4


async def test_karsilanmayan_ihtiyac_kaydedilir(client):  # noqa: F811
    iid, url = await _start(client)
    v = await _op(client, url, "plan")
    await _op(client, url, "run", v["items"][0]["id"])
    await _op(client, url, "done", v["items"][1]["id"])
    await _op(client, url, "done", v["items"][2]["id"])
    v = await _op(client, url, "unmet")
    assert v["reply"] and not v.get("closed")
    assert _q("SELECT count(*) FROM core.gap_hits h JOIN core.gaps g ON g.id = h.gap_id WHERE g.signal = 'unmet' AND h.intent_id = %s", iid)[0][0] == 1


async def test_baskasinin_adimlari_gorunmez(client):  # noqa: F811
    iid, url = await _start(client)
    v = await _op(client, url, "plan")
    client.cookies.clear()
    await _guest(client)
    assert (await client.get(url)).status_code in (403, 404)
    assert (await client.post(url, json={"op": "run", "step": v["items"][0]["id"]})).status_code in (403, 404)


async def test_zararli_istek_yurumez(client, monkeypatch):  # noqa: F811
    class Yasak(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            if purpose == "steps_plan":
                return LLMResult(text=json.dumps({"reply": "", "yasak": "Bunu yapamam; ama yasal yolu şu."}), provider="d", model="d")
            return await super().complete_json(system, user, purpose=purpose, **kw)

    iid, url = await _start(client)
    monkeypatch.setattr(llm, "_provider", Yasak(), raising=False)
    monkeypatch.setattr(llm, "get_provider", lambda *a, **k: Yasak(), raising=False)
    v = await _op(client, url, "plan")
    assert v["closed"] and "yasal" in v["reply"]
    assert (await client.get(f"/v1/jobs/{iid}")).json()["closed"]


async def _yaz(client, iid, text):
    return (await client.post("/v1/chat", json={"message": text, "intent_id": iid})).json()


async def test_iptal_isi_gercekten_kapatir(client):  # noqa: F811
    iid, url = await _start(client)
    await _op(client, url, "plan")
    r = await _yaz(client, iid, "İptal")                                       # hicbir adim bitmedi: sorulmaz
    assert r["closed"] and "kapattım" in r["reply"]
    assert (await client.get(f"/v1/jobs/{iid}")).json()["closed"]


async def test_ilerleyen_is_once_sorulur_yine_kapat_derse_kapanir(client):  # noqa: F811
    iid, url = await _start(client)
    v = await _op(client, url, "plan")
    await _op(client, url, "run", v["items"][0]["id"])
    r = await _yaz(client, iid, "İptal")
    assert r["ask_close"] and not r["closed"] and "kapattım" not in r["reply"]  # yapilmayan yapildi denmez
    await _yaz(client, iid, "Bir de yürüyüş grubu ekle")                        # devam etti: soru dustu
    assert (await _yaz(client, iid, "iptal"))["ask_close"]
    assert (await _yaz(client, iid, "Kapat"))["closed"]
    assert (await client.get(f"/v1/jobs/{iid}")).json()["closed"]


async def test_donusen_isin_adi_degisir_sayfa_adimi_sayfayi_acar(client):  # noqa: F811
    iid, url = await _start(client)
    await _op(client, url, "plan")
    await _yaz(client, iid, "Emekli değil, veteriner kliniği")
    v = (await client.get(url)).json()
    assert v["title"] == "Veteriner kliniği" and (await client.get(f"/v1/jobs/{iid}")).json()["title"] == "Veteriner kliniği"
    adim = v["items"][0]
    assert adim["who"] == "me" and [o["id"] for o in adim["ops"]] == ["start", "done"]
    child = (await _op(client, url, "start", adim["id"]))["opened"]["intent_id"]
    j = (await client.get(f"/v1/jobs/{child}")).json()
    assert j["route"] == "offer_booking" and j["phase"] == "setup" and j["parent"]["intent_id"] == iid
    assert (await client.get(url)).json()["items"][0]["state"] == "todo"
    _q("UPDATE core.intents SET phase = 'booking_live' WHERE id = %s", child)    # sayfa yayina cikti
    assert (await client.get(url)).json()["items"][0]["state"] == "done"


async def test_model_yolu_atlasa_da_sayfa_adimi_sayfayi_acar(client):  # noqa: F811
    iid, url = await _start(client)
    await _op(client, url, "plan")
    owner = _q("SELECT owner_id FROM core.intents WHERE id = %s", iid)[0][0]
    from app.db.pool import owner_tx

    async with owner_tx(owner) as conn:
        rs = await steps.rows(conn, owner, iid)
        yeni = [steps.StepIn(no=7, ne="Muhasebe bürom için işletme sayfası aç"), steps.StepIn(no=8, ne="Büronun kira sözleşmesini imzala")]
        await steps._save(conn, owner, iid, rs, yeni)
    v = (await client.get(url)).json()
    assert [[o["id"] for o in x["ops"]] for x in v["items"]] == [["start", "done"], ["done", "failed"]]
