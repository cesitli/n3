"""Anlamla eslestirme (124): vektor aday bulur, model bir kez okur, oneriler karari gosterir."""
import json

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from app.llm.base import LLMResult
from app.llm.fake import FakeProvider
from app.meaning import model, worker
from tests.test_flow_db import ADMIN, _guest, _to_pick, client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")

KAVRAM = {"araba": 0, "otomobil": 0, "vasıta": 0, "telefon": 1, "koltuk": 2, "oto": 0}      # gercek modelin yerine: ayni anlam ayni eksen


async def cevir(text: str) -> str:
    v = [0.0] * model.SIZE
    v[900] = 0.1
    for k, i in KAVRAM.items():
        if k in text.lower():
            v[i] = 1.0
    n = sum(x * x for x in v) ** .5
    return model.literal([x / n for x in v])


class Okuyan(FakeProvider):
    """Eslesmeyi okuyan model: kayitta `uyan` sozcuklerinden biri geciyorsa uyar. Sorulanlari tutar."""
    tier = 1

    def __init__(self, *uyan, bozuk=False):
        self.uyan, self.bozuk, self.sorulan = uyan, bozuk, []

    async def complete_json(self, system, user, *, purpose, **kw):
        if purpose != "match":
            return await super().complete_json(system, user, purpose=purpose, **kw)
        self.sorulan.append(d := json.loads(user))
        got = [x["no"] for x in d["kayitlar"] if any(u in x["metin"].lower() for u in self.uyan)]
        return LLMResult(provider="deneme", text="bozuk" if self.bozuk else json.dumps({"uyan": got}), model="deneme")


@pytest.fixture
def temiz():
    """Oteki denemelerin kayitlari ve isleri sirada beklemesin."""
    with psycopg.connect(ADMIN, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM core.listing_vectors")
        c.execute("DELETE FROM core.job_meaning")
        yield c


def _okuyucu(monkeypatch, *uyan, **kw):
    from app.llm import client as llm
    p = Okuyan(*uyan, **kw)
    monkeypatch.setattr(llm, "_provider", p)
    return p


async def _yayinla(cl, cumle) -> str:
    iid = await _to_pick(cl, cumle)
    r = await cl.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    return (await cl.get(f"/v1/jobs/{iid}/match")).json()["visibility"]["listing_id"]


async def _tara():
    while await worker.fill(cevir):
        pass
    await worker.jobs(cevir)


def _adla(c, lid, ad):
    """Kaydin adi ve konusu: arayanin sozcukleriyle hic ortagi olmasin."""
    c.execute("UPDATE core.nodes SET name = %s, attributes = attributes || %s WHERE id = %s", (ad, json.dumps({"topic": ad, "object": ad}), lid))


def _simdi(c):
    c.execute("UPDATE core.job_meaning SET due_at = now()")


async def _oneriler(cl, iid) -> list[dict]:
    return (await cl.get(f"/v1/jobs/{iid}/match")).json()["suggestions"]


async def test_baska_sozcukle_yazilan_karsilik_bulunur_ve_bir_kez_sorulur(client, temiz, monkeypatch):
    from app.main import app
    seller = await _guest(client)
    lid = await _yayinla(seller, "Arabamı satmak istiyorum")
    _adla(temiz, lid, "Temiz vasıta")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as buyer:
        await _guest(buyer)
        iid = (await buyer.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
        assert lid not in {x["listing_id"] for x in await _oneriler(buyer, iid)}      # harfleri benzemiyor
        p = _okuyucu(monkeypatch, "vasıta")
        await _tara()
        got = await _oneriler(buyer, iid)
        assert got[0]["listing_id"] == lid and got[0]["match"]
        sor = [d for d in p.sorulan if d["is"]["kisi"] == "ariyor"]
        assert len(sor) == 1 and "owner" not in json.dumps(p.sorulan)
        _simdi(temiz)
        await _tara()
        assert [d for d in p.sorulan if d["is"]["kisi"] == "ariyor"] == sor              # ayni kayit yeniden sorulmaz

        # Bekleyen ise sonradan gelen kayit kendiliginden baglanir; modele yalniz o sorulur
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as b2:
            yeni = await _yayinla(await _guest(b2), "Arabamı satmak istiyorum")
        _adla(temiz, yeni, "Dizel vasıta")
        p.sorulan.clear()
        _simdi(temiz)
        await _tara()
        assert {lid, yeni} <= {x["listing_id"] for x in await _oneriler(buyer, iid)}
        assert [[k["metin"].split(":")[0] for k in d["kayitlar"]] for d in p.sorulan if d["is"]["kisi"] == "ariyor"] == [["Dizel vasıta"]]

        # Yayindan kalkan kayit oneride de kalmaz; kapanan isin anlami ve kararlari silinir
        temiz.execute("UPDATE core.nodes SET status = 'archived' WHERE id = %s", (lid,))
        assert lid not in {x["listing_id"] for x in await _oneriler(buyer, iid)}
        assert not temiz.execute("SELECT 1 FROM core.listing_vectors WHERE node_id = %s", (lid,)).fetchone()
        assert (await buyer.post(f"/v1/jobs/{iid}/close", json={})).status_code == 200
        for t in ("job_meaning", "job_matches"):
            assert not temiz.execute(f"SELECT 1 FROM core.{t} WHERE intent_id = %s", (iid,)).fetchone()


async def test_sonradan_gelen_karsilik_bir_kez_haber_olur(client, temiz, monkeypatch):
    """Aradigi yoktu, is acik kaldi; uyan kayit gelince ana ekranda bir kez gorunur. Is baslarken yayinda olan ya da uymayan haber degildir."""
    from app import ratelimit
    from app.main import app
    ac = lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test")  # noqa: E731
    haber = lambda r: {x["listing_id"]: g for g in r.json()["news"] for x in g["items"]}  # noqa: E731
    eski = await _yayinla(await _guest(client), "Arabamı satmak istiyorum")
    _adla(temiz, eski, "Temiz vasıta")
    async with ac() as buyer, ac() as s2, ac() as s4, ac() as baska:
        await _guest(buyer)
        await _guest(baska)
        iid = (await buyer.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
        _okuyucu(monkeypatch, "vasıta")
        await _tara()
        assert (await buyer.get("/v1/news")).json() == {"news": []}
        yeni, uymaz = [await _yayinla(await _guest(x), "Arabamı satmak istiyorum") for x in (s2, s4)]
        _adla(temiz, yeni, "Dizel vasıta")
        _adla(temiz, uymaz, "Oto lastiği")
        _simdi(temiz)
        await _tara()
        h = haber(await buyer.get("/v1/news"))
        assert set(h) == {yeni} and h[yeni]["intent_id"] == iid and h[yeni]["total"] == 1
        assert not haber(await baska.get("/v1/news"))                                 # yalniz sahibi gorur
        assert (await baska.post(f"/v1/jobs/{iid}/news/seen", json={})).json() == {"ok": False} and haber(await buyer.get("/v1/news"))
        temiz.execute("UPDATE core.nodes SET status = 'archived' WHERE id = %s", (yeni,))
        assert not haber(await buyer.get("/v1/news"))                                 # yayindan kalkti
        temiz.execute("UPDATE core.nodes SET status = 'active' WHERE id = %s", (yeni,))
        assert (await buyer.post(f"/v1/jobs/{iid}/news/seen", json={})).json() == {"ok": True}
        _adla(temiz, yeni, "Dizel vasıta, bakımlı")                                   # metni degisti, yeniden okundu: ikinci kez haber olmaz
        _simdi(temiz)
        await _tara()
        assert yeni in {x["listing_id"] for x in await _oneriler(buyer, iid)} and not haber(await buyer.get("/v1/news"))
        ratelimit.reset()
        async with ac() as s3:
            son = await _yayinla(await _guest(s3), "Arabamı satmak istiyorum")
        _adla(temiz, son, "Benzinli vasıta")
        _simdi(temiz)
        await _tara()
        assert set(haber(await buyer.get("/v1/news"))) == {son}
        assert (await buyer.post(f"/v1/jobs/{iid}/close", json={})).status_code == 200
        assert not haber(await buyer.get("/v1/news"))                                 # kapanan is susar


async def test_uymayan_aday_onune_gecmez_ve_uyan_yoksa_oneri_uydurulmaz(client, temiz, monkeypatch):
    from app.main import app
    seller = await _guest(client)
    uymaz = await _yayinla(seller, "Arabamı satmak istiyorum")          # harfleri benziyor, model "karsilamaz" diyecek
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as s2:
        uyar = await _yayinla(await _guest(s2), "Arabamı satmak istiyorum")
        _adla(temiz, uyar, "Temiz vasıta")
        uzak = await _yayinla(s2, "Koltuk satmak istiyorum")
        _adla(temiz, uzak, "Koltuk")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as buyer:
        await _guest(buyer)
        iid = (await buyer.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
        _okuyucu(monkeypatch, "vasıta")
        await _tara()
        got = [x["listing_id"] for x in await _oneriler(buyer, iid)]
        assert got[0] == uyar and uzak not in got
        assert uymaz not in got                                          # "karsilamaz" denen hic gosterilmez


async def test_model_cevap_vermezse_is_sonra_yeniden_denenir(client, temiz, monkeypatch):
    seller = await _guest(client)
    await _yayinla(seller, "Arabamı satmak istiyorum")
    from app.main import app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as buyer:
        await _guest(buyer)
        iid = (await buyer.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
        p = _okuyucu(monkeypatch, "araba", bozuk=True)
        await _tara()
        assert p.sorulan and not temiz.execute("SELECT 1 FROM core.job_matches WHERE intent_id = %s", (iid,)).fetchone()
        assert temiz.execute("SELECT due_at BETWEEN now() AND now() + interval '20 minutes' AS ok FROM core.job_meaning WHERE intent_id = %s", (iid,)).fetchone()["ok"]
        assert await _oneriler(buyer, iid)                               # harf benzerliginden gelenler durur
        p.bozuk = False
        _simdi(temiz)
        await _tara()
        assert temiz.execute("SELECT fits FROM core.job_matches WHERE intent_id = %s", (iid,)).fetchone()["fits"]


async def test_kararlar_yalniz_sahibinin_ve_vektorler_uygulamaya_kapali(client, temiz, monkeypatch):
    from uuid import uuid4
    seller = await _guest(client)
    await _yayinla(seller, "Arabamı satmak istiyorum")
    _okuyucu(monkeypatch)
    await _tara()
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT count(*) FROM core.job_meaning").fetchone()[0]
        c.execute("SET LOCAL ROLE n3_app")
        c.execute("SELECT set_config('app.owner_id', %s, true)", (str(uuid4()),))
        assert c.execute("SELECT count(*) FROM core.job_meaning").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM core.job_matches").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT count(*) FROM core.listing_vectors")


async def test_ozel_nitelikli_is_siraya_girmez(client, temiz):
    seller = await _guest(client)
    iid = await _to_pick(seller, "Arabamı satmak istiyorum")
    assert temiz.execute("SELECT 1 FROM core.job_meaning WHERE intent_id = %s", (iid,)).fetchone()
    temiz.execute("UPDATE core.intents SET constraints = constraints || '{\"sensitive_flag\": true}' WHERE id = %s", (iid,))
    assert not temiz.execute("SELECT 1 FROM core.job_meaning WHERE intent_id = %s", (iid,)).fetchone()


async def test_fiyat_degisince_anlam_yeniden_yazilmaz_ad_degisince_yazilir(client, temiz, monkeypatch):
    lid = await _yayinla(await _guest(client), "Arabamı satmak istiyorum")
    _okuyucu(monkeypatch)
    await _tara()
    var = lambda: temiz.execute("SELECT embedding IS NOT NULL AS v FROM core.listing_vectors WHERE node_id = %s", (lid,)).fetchone()["v"]  # noqa: E731
    assert var()
    temiz.execute("UPDATE core.nodes SET attributes = attributes || '{\"price_note\": \"5000\"}' WHERE id = %s", (lid,))
    assert var()
    _adla(temiz, lid, "Karavan")
    assert not var()


async def test_oneriler_gorev_kurulmadan_da_calisir(client, temiz):
    from app.agent import match
    from app.db.pool import owner_tx
    cl = await _guest(client)
    iid = (await cl.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
    owner = temiz.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()["owner_id"]
    temiz.execute("ALTER TABLE core.job_matches RENAME TO job_matches_yok")
    try:
        async with owner_tx(owner) as conn:
            assert isinstance(await match.suggestions(conn, owner, await match._intent(conn, owner, iid)), list)
    finally:
        temiz.execute("ALTER TABLE core.job_matches_yok RENAME TO job_matches")


async def test_yeri_yazilmamis_kayit_yeri_olmayan_ise_de_bulunur(client, temiz, monkeypatch):
    lid = await _yayinla(await _guest(client), "Arabamı satmak istiyorum")
    temiz.execute("UPDATE core.nodes SET name = 'Temiz vasıta', attributes = (attributes - 'area' - 'place') || '{\"topic\": \"vasıta\", \"object\": \"vasıta\"}' WHERE id = %s", (lid,))
    from app.main import app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as buyer:
        await _guest(buyer)
        iid = (await buyer.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
        _okuyucu(monkeypatch, "vasıta")
        await _tara()
        assert lid in {x["listing_id"] for x in await _oneriler(buyer, iid)}


async def test_anlam_kaydin_butun_metninden_okunur(client, temiz, monkeypatch):
    """Ozelligi, secenegi, sundugu ve aciklamasinin sonu da okunur; fiyat girmez (127)."""
    lid = await _yayinla(await _guest(client), "Arabamı satmak istiyorum")
    oku = lambda: temiz.execute("SELECT core.listing_meaning(name, attributes) AS m FROM core.nodes WHERE id = %s", (lid,)).fetchone()["m"]  # noqa: E731
    temiz.execute("UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s", (json.dumps({
        "text": "Uzun bir tanıtım cümlesi. " * 30 + "Kapıya teslim edilir.", "fields": [{"label": "Renk", "value": "Mavi"}, {"label": "Tutar", "value": "1.250 TL"}],
        "product": {"options": [{"id": "x", "label": "Seçenek", "values": ["XL"]}]}}), lid))
    m = oku()
    assert "Kapıya teslim" in m and "Mavi" in m and "XL" in m and "1.250" not in m
    temiz.execute("UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s", (json.dumps({"offerings": [{"name": "Avize montajı", "price_try": 777}]}), lid))
    assert "Avize montajı" in oku() and "777" not in oku()

    # Bilgi yalniz aciklamanin sonunda: karsiligi arayan yine bulur ve model o bilgiyi gorur
    temiz.execute("UPDATE core.nodes SET name = 'Fırsat', attributes = (attributes - 'offerings') || %s WHERE id = %s",
                  (json.dumps({"topic": "fırsat", "object": "fırsat", "text": "Uzun bir tanıtım cümlesi. " * 30 + "Temiz vasıta."}), lid))
    from app.main import app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as buyer:
        await _guest(buyer)
        iid = (await buyer.post("/v1/chat", json={"message": "araba almak istiyorum"})).json()["intent_id"]
        _okuyucu(monkeypatch, "vasıta")
        await _tara()
        assert lid in {x["listing_id"] for x in await _oneriler(buyer, iid) if x["match"]}


async def test_yeniden_okunacak_kayit_sirasi_gelene_kadar_eski_anlamiyla_bulunur(client, temiz, monkeypatch):
    lid = await _yayinla(await _guest(client), "Arabamı satmak istiyorum")
    _okuyucu(monkeypatch)
    await _tara()
    satir = lambda: temiz.execute("SELECT embedding IS NOT NULL AS v, text_hash FROM core.listing_vectors WHERE node_id = %s", (lid,)).fetchone()  # noqa: E731
    yeni = satir()["text_hash"]
    temiz.execute("UPDATE core.listing_vectors SET text_hash = 'eski' WHERE node_id = %s", (lid,))          # 124'un kisa metniyle yazilmis
    temiz.execute("INSERT INTO core.listing_vectors_again VALUES (%s)", (lid,))
    temiz.execute("UPDATE core.nodes SET attributes = attributes || '{\"price_note\": \"5000\"}' WHERE id = %s", (lid,))
    assert satir()["v"]                                                  # fiyati degisti: beklerken eslestirmeden dusmez
    assert await worker.fill(cevir) == 1
    assert satir() == {"v": True, "text_hash": yeni} and not temiz.execute("SELECT 1 FROM core.listing_vectors_again").fetchone()
    assert await worker.fill(cevir) == 0


def test_isin_cumlesi_kisaltilmadan_okunur():
    from app import meaning
    c = {"first_message": "Merhaba, " + "uzun uzun anlatıyorum " * 12 + "kapıda kaldım"}
    assert "kapıda kaldım" in meaning.job_text({"constraints": c, "goal_summary": "", "kind": "x"})
