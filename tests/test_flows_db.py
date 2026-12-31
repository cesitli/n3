"""Bir isin sohbetinden baska islem baslatma (alt is), gercek PostgreSQL uzerinde (bkz. test_flow_db.py).

Yeni islem bagimsizdir: suren is, bekleyen karti ve yolu degismez; biri kapaninca ya da silinince oteki durur.
"""
import psycopg

from tests.test_flow_db import (  # noqa: F401  (fikstur ve atlama kurali)
    ADMIN,
    _guest,
    client,
    pytestmark,
)


def _q(sql: str, *args):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


async def _chat(cl, text: str, **kw) -> dict:
    r = await cl.post("/v1/chat", json={"message": text, **kw})
    assert r.status_code == 200, r.text
    return r.json()


async def _get(cl, iid: str) -> dict:
    r = await cl.get(f"/v1/jobs/{iid}")
    assert r.status_code == 200, r.text
    return r.json()


async def test_other_action_in_running_chat_starts_its_own_job(client):
    cl = await _guest(client)
    a = (await _chat(cl, "Evimi boyatmak istiyorum"))["intent_id"]
    before = await _get(cl, a)
    r = await _chat(cl, "bir de bisikletimi satmak istiyorum", intent_id=a)
    assert r["intent_id"] == a and r["card"] is None and len(r["spawned"]) == 1
    b = r["spawned"][0]["intent_id"]

    # suren is oldugu gibi: yolu, bekleyen karti, basligi
    after = await _get(cl, a)
    for k in ("route", "title", "phase", "progress"):
        assert after[k] == before[k], k
    assert after["card"]["card_id"] == before["card"]["card_id"]
    assert [c["intent_id"] for c in after["children"]] == [b] and after["parent"] is None

    # yeni islem kendi yolunda ve kendi sorusuyla ilerler
    kid = await _get(cl, b)
    assert kid["route"] == "sell_asset" and kid["parent"] == {"intent_id": a, "title": before["title"]}
    r = await cl.post(f"/v1/jobs/{b}/next", json={})
    assert r.status_code == 200 and r.json()["card"], r.text

    # ayni istek yinelenirse kopyasi acilmaz
    r = await _chat(cl, "bir de bisikletimi satmak istiyorum", intent_id=a)
    assert [x["intent_id"] for x in r["spawned"]] == [b]
    assert len((await _get(cl, a))["children"]) == 1

    # bagimsizlik: ust is kapanir ve sohbeti silinir, baslattigi islem surer
    assert (await cl.post(f"/v1/jobs/{a}/close", json={})).status_code == 200
    assert (await cl.post(f"/v1/jobs/{a}/erase", json={})).json()["kept"] is True
    assert (await _get(cl, b))["card"]
    # ters yonde: alt is kapanir, ust isin kaydi durur ve sonucu orada gorunur
    assert (await cl.post(f"/v1/jobs/{b}/close", json={})).status_code == 200
    kids = (await _get(cl, a))["children"]
    assert kids[0]["closed"] is True and kids[0]["status"] == "Vazgeçtim"


async def test_start_from_window_links_only_new_jobs(client):
    cl = await _guest(client)
    old = (await _chat(cl, "Bisikletimi satmak istiyorum"))["intent_id"]
    a = (await _chat(cl, "Evimi boyatmak istiyorum"))["intent_id"]
    b = (await _chat(cl, "Kombim arızalı, usta lazım", parent=a))["intent_id"]
    assert b not in (a, old)
    assert [c["intent_id"] for c in (await _get(cl, a))["children"]] == [b]
    # zaten suren ise donulduyse bu sohbetten baslamis sayilmaz; dongu kurulmaz
    assert (await _chat(cl, "Bisikletimi satmak istiyorum", parent=a))["intent_id"] == old
    await _chat(cl, "Evimi boyatmak istiyorum", parent=b)
    assert (await _get(cl, old))["parent"] is None and (await _get(cl, a))["parent"] is None
    # selamlasma is acmaz
    assert (await _chat(cl, "merhaba", parent=a))["intent_id"] is None


async def test_message_after_confirm_starts_linked_job(client):
    """Ozeti onaylanmis isin sohbetine yazilan yeni istek ayri is olur ve nereden basladigi yazilir."""
    cl = await _guest(client)
    a = (await _chat(cl, "Evimi boyatmak istiyorum"))["intent_id"]
    _q("UPDATE core.intents SET phase = 'awaiting_quotes', state = 'awaiting_external' WHERE id = %s", a)
    b = (await _chat(cl, "Bisikletimi satmak istiyorum", intent_id=a))["intent_id"]
    assert b != a and (await _get(cl, b))["parent"]["intent_id"] == a
    assert (await _get(cl, a))["phase"] == "awaiting_quotes"


async def test_parent_must_be_own_job(client):
    cl = await _guest(client)
    a = (await _chat(cl, "Evimi boyatmak istiyorum"))["intent_id"]
    cl.cookies.clear()
    await _guest(cl)
    b = (await _chat(cl, "Bisikletimi satmak istiyorum", parent=a))["intent_id"]
    assert (await _get(cl, b))["parent"] is None
    assert _q("SELECT parent_intent_id FROM core.intents WHERE id = %s", b) == [(None,)]


async def test_giving_up_and_asking_for_something_else(client):
    """"İptal ve ... istiyorum": iptal suren isedir. Yeni istek ayri is olarak baslar, "iptal" ona tasinmaz; suren isi kapatmak sorulur."""
    import json

    from app.llm import client as llm
    from app.llm.base import LLMResult
    from app.llm.fake import FakeProvider

    cl = await _guest(client)
    a = (await _chat(cl, "Evimi boyatmak istiyorum"))["intent_id"]

    class Model(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            c = json.loads(user.split("\n\nOnceki")[0]) if purpose == "converse" else {}
            if "ptal" not in str(c.get("yeni_mesaj")):
                return await super().complete_json(system, user, purpose=purpose, **kw)
            return LLMResult(text=json.dumps({"kind": "smalltalk", "vazgec": True, "reply": "Tamam.", "card": None, "also": [
                {"kind": "sell_asset", "title": "Bisikletimi satmak", "object": "bisiklet", "action": "satmak"}]}), provider=self.name, model="d")
    llm.set_provider(Model())
    try:
        r = await _chat(cl, "İptal ve bisikletimi satacağım", intent_id=a)
        b = (await _chat(cl, "Arabamı yıkatmak istiyorum"))["intent_id"]
        net = await _chat(cl, "İptal, bisikletimi satacağım", intent_id=b)
    finally:
        llm.set_provider(None)
    assert net["spawned"] and not net["ask_close"] and (await _get(cl, b))["closed"]      # birakma sozu acik: sorulmaz
    assert r["ask_close"] and not r["closed"] and [x["title"] for x in r["spawned"]] == ["Bisikletimi satmak"]
    ilk = _q("SELECT constraints ->> 'first_message' FROM core.intents WHERE id = %s", r["spawned"][0]["intent_id"])[0][0]
    assert "ptal" not in ilk and _q("SELECT state FROM core.intents WHERE id = %s", a)[0][0] not in ("closed", "cancelled")


async def test_giving_up_word_stays_out_of_the_new_title(client):
    """Ana ekranda "iptal/neyse, ... istiyorum": birakma sozu onceki konusmayadir, yeni isin adina girmez. Sozcugu cekirdek aramaz, model anlar."""
    import json

    from app.llm import client as llm
    from app.llm.fake import FakeProvider

    class Model(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            r = await super().complete_json(system, user, purpose=purpose, **kw)
            if purpose == "converse":
                r.text = json.dumps({**json.loads(r.text), "title": "Evimi boyatmak"})
            return r
    cl = await _guest(client)
    llm.set_provider(Model())
    try:
        iid = (await _chat(cl, "Neyse, evimi boyatmak istiyorum"))["intent_id"]
    finally:
        llm.set_provider(None)
    assert (await _get(cl, iid))["title"] == "Evimi boyatmak"


async def _setup(cl, soz="Kuaför salonum için randevu vereceğim") -> str:
    j = await _chat(cl, soz)
    assert (await _get(cl, j["intent_id"]))["phase"] == "setup"
    return j["intent_id"]


async def test_iptal_sayfa_kurma_isini_de_kapatir(client):
    """Is hangi asamada olursa olsun birakma sozu isi kapatir; yaniti cekirdek yazar, yapilmayan yapildi denmez."""
    for soz in ("İptal", "bu işi kapat", "tamam, vazgeçtim"):
        cl = await _guest(client)
        a = await _setup(cl)
        r = await _chat(cl, soz, intent_id=a)
        assert r["closed"] and "kapattım" in r["reply"] and (await _get(cl, a))["closed"], soz
        cl.cookies.clear()


async def test_yayindaki_sayfa_once_sorulur_evet_derse_kapanir(client):
    from tests.test_booking_db import SETUP

    cl = await _guest(client)
    a = await _setup(cl)
    r = await cl.post(f"/v1/jobs/{a}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    lid = r.json()["listing_id"]
    r = await _chat(cl, "Kapat", intent_id=a)                                  # yayinda: yalniz pencere kapanir, sayfa durur
    assert r["leave"] and not r["closed"] and not r["ask_close"] and "yayında kalıyor" in r["reply"] and not (await _get(cl, a)).get("closed")
    r = await _chat(cl, "bu işi kapat", intent_id=a)                           # isin kendisini soyledi: sorulur
    assert r["ask_close"] and not r["closed"] and "Yayındaki" in r["reply"] and not (await _get(cl, a)).get("closed")
    assert (await cl.get(f"/v1/listings/{lid}")).status_code == 200
    r = await _chat(cl, "evet", intent_id=a)
    assert r["closed"] and (await _get(cl, a))["closed"]
    assert _q("SELECT status FROM core.nodes WHERE id = %s", lid) == [("archived",)]


async def test_iptal_edip_baska_sey_isteyen(client):
    cl = await _guest(client)
    a = await _setup(cl)
    r = await _chat(cl, "iptal, evimi boyatmak istiyorum", intent_id=a)
    assert (await _get(cl, a))["closed"] and r["intent_id"] not in (None, a) and "kapattım" in r["reply"]
    ilk = _q("SELECT constraints ->> 'first_message' FROM core.intents WHERE id = %s", r["intent_id"])[0][0]
    assert ilk == "evimi boyatmak istiyorum"


async def test_model_vazgecti_derse_kapatmak_sorulur_soru_isi_kapatmaz(client):
    import json

    from app.llm import client as llm
    from app.llm.base import LLMResult
    from app.llm.fake import FakeProvider

    class Model(FakeProvider):
        async def complete_json(self, system, user, *, purpose, **kw):
            soz = str(json.loads(user.split("\n\nOnceki")[0]).get("ilk_cumle")) if purpose == "converse" else ""
            if not ("caydım" in soz or "nasıl iptal" in soz):
                return await super().complete_json(system, user, purpose=purpose, **kw)
            out = {"kind": "smalltalk", "reply": "Tamam, açmıyorum.", "card": None, **({"vazgec": True} if "caydım" in soz else {"yap": "kapat", "devam": 1})}
            return LLMResult(text=json.dumps(out), provider=self.name, model="d")

    cl = await _guest(client)
    a = await _setup(cl)
    llm.set_provider(Model())
    try:
        r = await _chat(cl, "nasıl iptal ediliyor bu", intent_id=a)
        assert not r["closed"] and not (await _get(cl, a)).get("closed")
        r = await _chat(cl, "sayfa açmaktan caydım", intent_id=a)
        assert r["ask_close"] and "kapatayım mı" in r["reply"] and not (await _get(cl, a)).get("closed")
        r = await _chat(cl, "evet", intent_id=a)
    finally:
        llm.set_provider(None)
    assert r["closed"] and "kapattım" in r["reply"] and (await _get(cl, a))["closed"]
