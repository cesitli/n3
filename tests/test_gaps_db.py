"""Sistemin yapamadigi isler (136): isaretler, tekillestirme, kisisel bilgi, yonetim karari, gece gorevi."""
import json
import uuid

import httpx
import psycopg
import pytest

from app import gaps
from app.agent import replylearn
from app.llm.base import LLMResult
from app.llm.fake import FakeProvider
from tests.test_flow_db import ADMIN, _guest
from tests.test_flow_db import client as _client  # noqa: F401


def test_itiraz_kisa_sozdur():
    assert replylearn.objects("Yanlış anladın") and replylearn.objects("onu demedim ben")
    assert not replylearn.objects("Teşekkürler, tam istediğim buydu")
    assert not replylearn.objects("Geçen hafta aldığım koltuğun rengi yanlış geldi, satıcıya yazdım ama bir türlü değiştirmediler")


def test_sozluk_tutarli():
    b = gaps.book()
    assert {"cannot", "refused", "not_understood", "wrong", "expired", "no_model"} <= set(b["signals"])
    assert b["ways"] and b["limits"]["batch"] and any(x["open"] for x in b["statuses"].values()) and any(x.get("again") for x in b["statuses"].values())


pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


@pytest.fixture
async def client(_client):  # noqa: F811
    _q("DELETE FROM core.gaps")
    _q("DELETE FROM core.gap_fixes")
    return _client


def _q(sql, *a):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else None


def _rows():
    return _q("""SELECT g.signal, g.label, coalesce(f.status, 'open'), count(DISTINCT h.owner_id) FROM core.gaps g LEFT JOIN core.gap_hits h ON h.gap_id = g.id
                  LEFT JOIN core.gap_fixes f ON f.id = g.fix_id GROUP BY g.id, f.id ORDER BY g.first_at""")


class Model(FakeProvider):
    """Sirayla verilen turlari dondurur."""
    def __init__(self, *turlar):
        self.turlar = list(turlar)

    async def complete_json(self, system, user, *, purpose, **kw):
        if purpose != "converse":
            return await super().complete_json(system, user, purpose=purpose, **kw)
        tur = self.turlar.pop(0) if len(self.turlar) > 1 else self.turlar[0]
        return LLMResult(provider="deneme", model="deneme", text=tur if isinstance(tur, str) else json.dumps(tur))


def _cevap(eksik=None, reply="Bileti buradan kesemiyorum. Havayolunun sitesinden alabilirsin; sana kontrol listesi hazırladım."):
    return {"reply": reply, "kind": "answer", "suggestions": [], "eksik": eksik}


def _model(monkeypatch, *turlar):
    from app.llm import client as llm

    monkeypatch.setattr(llm, "_provider", Model(*turlar))


async def _yaz(cl, metin, **k):
    r = await cl.post("/v1/chat", json={"message": metin, **k})
    assert r.status_code == 200, r.text
    return r.json()


async def test_yapilamayan_is_kisi_basina_bir_kez_sayilir(client, monkeypatch):
    from app.main import app
    _model(monkeypatch, _cevap("Uçak bileti almak"), _cevap("Uçak bileti satın almak"), _cevap("Otobüs bileti almak"))
    cl = await _guest(client)
    await _yaz(cl, "Yarına uçak bileti lazım")
    await _yaz(cl, "Bana uçak bileti al")                     # ayni is, baska soyleyis: tek satir, tek kisi
    await _yaz(cl, "Otobüs bileti al")
    rows = _rows()
    assert [(r[0], r[1], r[3]) for r in rows] == [("cannot", "Uçak bileti almak", 1), ("cannot", "Otobüs bileti almak", 1)]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as other:
        _model(monkeypatch, _cevap("uçak bileti almak"))
        await _guest(other)
        await _yaz(other, "uçak bileti istiyorum")
    assert {r[1]: r[3] for r in _rows()}["Uçak bileti almak"] == 2


async def test_cevap_yetiyorsa_eksik_yazilmaz(client, monkeypatch):
    _model(monkeypatch, _cevap(None, "Havalimanına iki saat önce gitmen yeterli."))
    await _yaz(await _guest(client), "Havalimanına ne zaman gitmeliyim")
    assert _rows() == []


async def test_kisisel_bilgi_ve_ozel_nitelikli_metin_yazilmaz(client, monkeypatch):
    _model(monkeypatch, _cevap("0532 111 22 33 numarasını aramak"), _cevap("Kanser tedavisi randevusu almak"))
    cl = await _guest(client)
    await _yaz(cl, "Şu numarayı ara")
    await _yaz(cl, "Bana randevu al")
    labels = [r[1] for r in _rows()]
    assert "532" not in labels[0] and "aramak" in labels[0]
    assert labels[1] == gaps.book()["special"]


async def test_ogrenmeye_katilmayan_sayilmaz(client, monkeypatch):
    _model(monkeypatch, _cevap("Uçak bileti almak"))
    cl = await _guest(client)
    me = _q("SELECT owner_id FROM core.auth_tokens WHERE token_type = 'session' ORDER BY created_at DESC LIMIT 1")[0][0]
    _q("UPDATE core.nodes SET attributes = attributes || '{\"dataset_opt_out\": true}' WHERE id = %s", me)
    await _yaz(cl, "Uçak bileti al")
    assert _rows() == []


async def test_yanlis_anladin_onceki_istegi_yazar(client, monkeypatch):
    _model(monkeypatch, _cevap(None, "Bahçe için birkaç fikir: gölgelik, çim, çit."))
    cl = await _guest(client)
    await _yaz(cl, "Bahçeye ne yapılır")
    await _yaz(cl, "Yanlış anladın", talk=1)          # ekranda bir onceki mesaj duruyor
    assert [(r[0], r[1]) for r in _rows()] == [("wrong", "Bahçeye ne yapılır")]


async def test_model_yanit_vermezse_ayri_sayilir(client, monkeypatch):
    _model(monkeypatch, "bozuk")
    await _yaz(await _guest(client), "Evimi boyatmak istiyorum")
    assert ("no_model", gaps.book()["signals"]["no_model"]["name"]) in [(r[0], r[1]) for r in _rows()]


async def test_acilamayan_islem_adimli_ise_doner(client, monkeypatch):
    """Eskiden is acilamaz, yalniz kayda yazilirdi. Simdi adim adim yurur; yapilamayan kismi adimlar cikinca yazilir (test_steps_db)."""
    _model(monkeypatch, {"reply": "Bunun için birkaç bilgi gerekiyor.", "kind": "new_action", "goal_summary": "Eleman almak",
                         "yeni_islem": {"label": "Eleman almak", "akis": "yok", "tanim": "İşe eleman almak"},
                         "card": {"title": "Eleman", "components": [{"type": "single_select", "id": "ne", "label": "Hangi iş?", "options": [
                             {"id": "a", "label": "Garson"}, {"id": "b", "label": "Aşçı"}]}],
                             "actions": [{"id": "next", "kind": "submit", "label": "Devam"}]}})
    cl = await _guest(client)
    r = await _yaz(cl, "Lokantama eleman almak istiyorum")
    assert (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()["route"] == "solve"
    assert "refused" not in [r[0] for r in _rows()]


async def test_suresi_dolan_is_gece_bir_kez_sayilir(client, monkeypatch):
    cl = await _guest(client)
    iid = (await _yaz(cl, "Evimi boyatmak istiyorum"))["intent_id"]
    _q("DELETE FROM core.gaps")
    assert await gaps.expired() == 0
    _q("UPDATE core.intents SET ttl_expires_at = now() - interval '1 hour' WHERE id = %s", iid)
    assert await gaps.expired() >= 1
    n = _q("SELECT count(*) FROM core.gap_hits WHERE intent_id = %s", iid)[0][0]
    await gaps.expired()
    assert n == 1 and _q("SELECT count(*) FROM core.gap_hits WHERE intent_id = %s", iid)[0][0] == 1
    assert all("boyatmak" not in r[1].lower() for r in _rows())          # kisinin cumlesi degil, islemin ve turun adi


async def _yonetici():
    me = _q("SELECT owner_id FROM core.auth_tokens WHERE token_type = 'session' ORDER BY created_at DESC LIMIT 1")[0][0]
    _q("SELECT core.admin_grant(%s, '{catalog}')", me)
    return me


async def test_sistem_nedeni_ve_cozumu_yazar_yonetici_karar_verir(client, monkeypatch):
    _model(monkeypatch, _cevap("Uçak bileti almak"), _cevap("Otobüs bileti almak"), _cevap("Uçak bileti almak"))
    cl = await _guest(client)
    await _yaz(cl, "Uçak bileti al")
    await _yaz(cl, "Otobüs bileti al")
    assert (await cl.post("/v1/admin/gaps/look")).status_code == 403
    me = await _yonetici()
    v = (await cl.get("/v1/admin")).json()["gaps"]
    assert v["items"] == [] and v["loose"]["total"] == 2 and v["loose"]["items"][0]["why"]

    r = await cl.post("/v1/admin/gaps/look")
    assert r.status_code == 200 and r.json()["looked"] == 2, r.text       # liste ayiklamak yok: sistem gruplar
    v = (await cl.get("/v1/admin")).json()["gaps"]
    (x,) = v["items"]
    assert v["loose"]["total"] == 0 and x["cause"] and x["solution"] and x["way"] and x["week"] == 1 and len(x["asked"]) == 2
    assert str(me) not in json.dumps(v)
    url = f"/v1/admin/gaps/{x['id']}"
    assert (await cl.post(url, json={"status": "olmayan"})).status_code == 422
    assert (await cl.post(f"/v1/admin/gaps/{uuid.uuid4()}", json={"status": "done"})).status_code == 404
    assert (await cl.post(url, json={"status": "planned"})).status_code == 200
    assert (await cl.get("/v1/admin")).json()["gaps"]["items"][0]["status_label"]            # yapilacak olan listede kalir
    assert (await cl.post(url, json={"status": "done"})).status_code == 200
    assert (await cl.get("/v1/admin")).json()["gaps"]["items"] == []
    await _yaz(cl, "Uçak bileti alır mısın")
    assert {r[2] for r in _rows()} == {"open"}                                                # yapiliyor denmisti, yine yasandi
    await cl.post(url, json={"status": "barred"})
    await _yaz(cl, "Uçak bileti al lütfen")
    assert {r[2] for r in _rows()} == {"barred"}


async def test_gece_kendiliginden_inceler_yeni_eksik_eski_oneriye_girer(client, monkeypatch):
    _model(monkeypatch, _cevap("Uçak bileti almak"), _cevap("Vapur bileti almak"))
    cl = await _guest(client)
    await _yaz(cl, "Uçak bileti al")
    _q("UPDATE core.admins SET revoked_at = now() WHERE revoked_at IS NULL")
    assert await gaps.nightly() == 0                                                          # yonetici yoksa model cagrilmaz
    await _yonetici()
    assert await gaps.nightly() == 1
    assert await gaps.nightly() == 0                                                          # yeni eksik yoksa model cagrilmaz
    await _yaz(cl, "Vapur bileti al")
    assert await gaps.nightly() == 1
    assert _q("SELECT count(*) FROM core.gap_fixes")[0][0] in (1, 2)


async def test_kurulmamissa_sohbet_surer(client, monkeypatch):
    _model(monkeypatch, _cevap("Uçak bileti almak"))
    cl = await _guest(client)
    _q("ALTER FUNCTION core.gap_add(text, text, text, uuid, text[]) RENAME TO gap_add_x")
    try:
        assert (await _yaz(cl, "Uçak bileti al"))["reply"]
    finally:
        _q("ALTER FUNCTION core.gap_add_x(text, text, text, uuid, text[]) RENAME TO gap_add")
