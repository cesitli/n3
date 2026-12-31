"""Aranan ad, modelin sectigi rafin disinda da aranir (shelf._elsewhere): tedarikcinin kategorisi urunu baska ture dusurmus olabilir."""
import json
from uuid import uuid4

import pytest

from app import catalog
from app.agent import peers, shelf
from app.agent.wants import Pick
from app.db.pool import anon_tx, owner_tx
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401
from tests.test_guide_db import _q

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _kisi():
    o = _q("INSERT INTO core.nodes (kind, name) VALUES ('person', 'Raf denemesi') RETURNING id")[0][0]
    _q("UPDATE core.nodes SET owner_id = id WHERE id = %s RETURNING 1", o)
    return o


def _urun(ad, tur, tutar=450, stok=5):
    a = {"side": "supply", "type": tur, "topic": ad.lower(), "expires_at": "2099-01-01T00:00:00Z", "kind": "sell_asset", "supply": {"feed": "x"},
         "fields": [{"label": "Fiyat", "value": f"{tutar} TL"}], "order": {"items": [{"name": ad, "price_try": tutar, "stock": stok}]}}
    return str(_q("INSERT INTO core.nodes (owner_id, kind, name, status, visibility, source, source_ref, attributes) VALUES (%s, 'listing', %s, 'active', 'public', 'supply', %s, %s) RETURNING id",
                  _kisi(), ad, uuid4().hex, json.dumps(a))[0][0])


@pytest.fixture
async def raf(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(catalog, "_current", catalog.current())
    async with anon_tx() as conn:
        await catalog.refresh(conn)
    sorulan = []

    async def ayni(conn, owner, text, names, asked=()):      # model: adinda gecen her sey istenen sey degildir
        sorulan.append(names)
        return {i for i, n in enumerate(names) if "zurna" in n.lower() and "askısı" not in n.lower()}, {}
    monkeypatch.setattr(shelf, "_same", ayni)
    shelf.forget()
    yield sorulan
    shelf.forget()
    _q("UPDATE core.nodes SET status = 'archived' WHERE source = 'supply' AND name ~* 'zurna|davul' RETURNING 1")


async def test_urun_baska_rafta_da_bulunur(raf):
    ic, dis = "giyim", next(k for k in catalog.current().types if "giyim" not in catalog.path(k) and "urun" in catalog.path(k))
    ben = _kisi()
    _urun("Davul", ic)
    _urun("Zurna Askısı", dis)
    ucuz, pahali = _urun("Yüksek Sesli Zurna", dis, 300), _urun("Ahşap Zurna", dis, 900)
    _urun("Tükenen Zurna", dis, stok=0)

    async def sor(cumle):
        async with owner_tx(ben) as conn:
            return await shelf.show(conn, ben, [Pick(tur=catalog.get(ic).label, ad=["zurna"])], cumle)
    b = await sor("Zurna alacağım")
    assert {x["listing_id"] for x in b["items"]} == {ucuz, pahali} and b["total"] == 2, b
    b = await sor("500 liraya kadar zurna alacağım")
    assert [x["listing_id"] for x in b["items"]] == [ucuz], b
    _q("UPDATE core.nodes SET status = 'archived' WHERE id = ANY(%s::uuid[]) RETURNING 1", [ucuz, pahali])
    assert not ((await sor("Zurna alacağım")) or {}).get("items")          # yalniz askisi kaldi: zurna diye gosterilmez


async def test_kendi_rafinda_olan_urun_icin_obur_raflara_bakilmaz(raf):
    dis = next(k for k in catalog.current().types if "giyim" not in catalog.path(k) and "urun" in catalog.path(k))
    burada, _ = _urun("Zurna", "giyim"), _urun("Uzak Zurna", dis)
    ben = _kisi()
    async with owner_tx(ben) as conn:
        b = await shelf.show(conn, ben, [Pick(tur=catalog.get("giyim").label, ad=["zurna"])], "Zurna alacağım")
    assert [x["listing_id"] for x in b["items"]] == [burada] and not raf


async def test_pencerenin_saginda_katalog_urunleri_de_durur(raf):
    bu, benzer, _ = _urun("Kara Zurna", "giyim"), _urun("Kara Zurna Takımı", "giyim", 700), _urun("Davul", "giyim")
    async with owner_tx(_kisi()) as conn:
        r = await peers.of(conn, bu)
    assert [(x["listing_id"], x["lines"]) for x in r["items"]] == [(benzer, [{"name": None, "price": "700 TL"}])], r


class _Model:
    """Sirayla verilen yanitlari dondurur; gordugu girdileri saklar."""
    name, tier = "scripted", 0

    def __init__(self, *outs):
        from app.llm.fake import FakeProvider
        self.fake, self.outs, self.seen = FakeProvider(), list(outs), []

    async def complete_json(self, system, user, *, purpose, **kw):
        from app.llm.base import LLMResult
        if purpose != "converse":
            return await self.fake.complete_json(system, user, purpose=purpose)
        self.seen.append(user)
        return LLMResult(text=json.dumps(self.outs.pop(0) if len(self.outs) > 1 else self.outs[0], ensure_ascii=False), provider="scripted", model="scripted")


def _soru(baslik, *secenek, kimlik="secim"):
    return {"title": baslik, "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
            "components": [{"type": "single_select", "id": kimlik, "label": f"{baslik} hangisi?", "required": True, "allow_other": False,
                            "options": [{"id": i, "label": ad} for i, ad in secenek]}]}


NE = {"reply": "Almak mı, satmak mı?", "kind": "unclear", "object": "üfleç", "card": _soru("Seçim", ("buy", "Almak"), ("sell", "Satmak"))}


@pytest.fixture
def model():
    from app.llm import client as llm

    def kur(*outs):
        llm.set_provider(m := _Model(*outs))
        return m
    yield kur
    llm.set_provider(None)


def _raf(tur):
    return [{"tur": catalog.get(tur).label, "ad": ["zurna"]}]


def _liste(d):
    return next((b for b in (d.get("screen") or {}).get("blocks", []) if b["type"] == "results"), None)


async def test_yalniz_adini_yazana_ne_yapacagi_sorulmadan_urunler_gelir(client, raf, model):  # noqa: F811
    """"Atlet" (ekran goruntusu, 2027-01-01): model "almak mı satmak mı" derse karari bir kez geri sorulur."""
    lid = _urun("Ahşap Zurna", "giyim")
    await _guest(client)
    m = model(NE, {"reply": "Bakalım.", "kind": "answer", "raflar": _raf("giyim"), "oku": [{"kaynak": "arama", "ne": "üfleç"}]})
    d = (await client.post("/v1/chat", json={"message": "Üfleç"})).json()
    assert len(m.seen) == 2 and d["intent_id"] is None and [x["listing_id"] for x in _liste(d)["items"]] == [lid], d
    m = model(NE)                                                 # bir is isteyen ama hangisi belli olmayan: soru yerinde
    d = (await client.post("/v1/chat", json={"message": "Üflecimle bir şey yapmak istiyorum"})).json()
    assert len(m.seen) == 1 and d["intent_id"] and d["card"], d


async def test_kartta_almak_secilince_once_satistaki_urunler_gelir(client, raf, model):  # noqa: F811
    lid = _urun("Ahşap Zurna", "giyim")

    async def sec(*outs):
        await _guest(client)
        model(NE)
        d = (await client.post("/v1/chat", json={"message": "Üflecimle bir şey yapmak istiyorum"})).json()
        m = model(*outs)
        r = await client.post("/v1/cards/answer", json={"card_id": d["card"]["card_id"], "answers": {"secim": {"value": "buy"}}})
        assert r.status_code == 200, r.text
        jobs = (await client.get("/v1/jobs")).json()["jobs"]
        assert [j["intent_id"] for j in jobs] == [d["intent_id"]]      # is acik kalir, ikincisi acilmaz
        return r.json(), [json.loads(x.split("\n\nOnceki")[0]) for x in m.seen]
    al = {"reply": "Bakıyorum.", "kind": "buy", "card": None, "raflar": _raf("giyim")}
    d, girdi = await sec(al)
    b = _liste(d)
    assert [x["listing_id"] for x in b["items"]] == [lid] and not b["start"] and d["card"], d
    assert catalog.get("giyim").label in girdi[0]["satistaki_turler"]
    # satista yoksa bos soz verilmez: modele bulunamadigi soylenir ve isin sorusu gelir
    d, girdi = await sec({**al, "raflar": [{"tur": "Olmayan tür", "ad": ["kaval"]}]}, {"reply": "Hangi renk?", "kind": "buy", "card": _soru("Renk", ("ak", "Ak"), ("kara", "Kara"), kimlik="renk")})
    assert _liste(d) is None and d["card"]["title"] == "Renk" and girdi[-1]["satista_yok"] and "satistaki_turler" not in girdi[-1]
