"""Sozlukte olmayan islem (061): model tanimlar, cekirdek denetler, oneren kullanicinin isi hemen yurur.

"fatura kesmek" artik teklif istegine dusmez ve sonucsuz da kalmaz: model islemi belge akisiyla (record) onerir,
is modelin sorulariyla ilerler, ozet onaylaninca belge hazirlanir ve is belgenin adiyla ('Fatura hazırlandı') kapanir.
"""
import json

import psycopg

from app.llm.base import LLMResult
from tests.onayli import onayli
from tests.test_flow_db import ADMIN, _guest, client, pytestmark  # noqa: F401

FATURA = {"label": "Fatura kesmek", "akis": "record", "tanim": "bir musteriye fatura kesmek icin bilgileri toplamak",
          "sorular": [{"id": "alici", "soru": "Kime kesilecek?"}, {"id": "kdv", "soru": "KDV dahil mi?"},
                      {"id": "tutar", "soru": "Tutar ne kadar?"}],
          "risk": "legal"}


class Scripted:
    """Ilk tur: new_action + ilk iki soru. Sonraki tur: isin kendi turu, hazir."""
    name, tier = "scripted", 3

    def __init__(self, proposal):
        from app.llm.fake import FakeProvider
        self.fake, self.proposal, self.calls = FakeProvider(), proposal, []

    async def complete_json(self, system, user, *, purpose):
        if purpose != "converse":
            return await self.fake.complete_json(system, user, purpose=purpose)
        ctx = json.loads(user.split("\n\nOnceki cikti")[0])
        self.calls.append(ctx)
        if not ctx.get("niyet"):
            out = {"reply": "Fatura kesmek istiyorsun; birkaç bilgi alayım.", "kind": "new_action",
                   "goal_summary": "Müşteriye fatura kesmek", "yeni_islem": self.proposal,
                   "card": {"title": "Fatura bilgileri", "components": [
                       {"type": "text", "id": "alici", "label": "Kime kesilecek?", "required": False, "max_len": 120},
                       {"type": "single_select", "id": "kdv", "label": "KDV dahil mi?", "required": True,
                        "allow_other": False, "options": [{"id": "dahil", "label": "Dahil"},
                                                          {"id": "haric", "label": "Hariç"}]}],
                       "actions": [{"id": "next", "kind": "submit", "label": "Devam"}]}}
        else:
            out = {"reply": "Tamam, gerekenleri aldım; son kontrolü yapalım.", "kind": ctx["niyet"],
                   "goal_summary": "Müşteriye fatura kesmek", "ready": True, "card": None}
        return LLMResult(text=json.dumps(out, ensure_ascii=False), provider="scripted", model="scripted")


async def test_unknown_action_is_built_and_closes_with_a_document(client):  # noqa: F811
    from app import actions
    from app.llm import client as llm

    with psycopg.connect(ADMIN, autocommit=True) as c:   # onceki calismalarin onerisi (baska sorularla) kalmasin
        c.execute("""DELETE FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND name = 'fatura_kesmek'
                      AND status = 'proposed'""")
    actions.current().proposed.pop("fatura_kesmek", None)
    prov = Scripted(FATURA)
    llm.set_provider(prov)
    try:
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "faturalarımı kesmek istiyorum"})).json()
        # tutar sorusu olan belge (065): soru karti ve ozet yok, dogrudan belge formu
        iid = r["intent_id"]
        assert r["card"] is None and "formda" in r["reply"]
        d = (await cl.get(f"/v1/jobs/{iid}")).json()
        assert d["route"] == "fatura_kesmek" and d["phase"] == "doc_draft" and actions.is_proposed("fatura_kesmek")
        with psycopg.connect(ADMIN) as c:
            assert c.execute("SELECT kind FROM core.intents WHERE id = %s", (iid,)).fetchone() == ("fatura_kesmek",)
        dr = (await cl.get(f"/v1/jobs/{iid}/document-draft")).json()
        # olcusuz sorular kendi sozcuklerinden: tutar -> kalem, "KDV dahil mi?" -> dahil kutusu, kime -> alici
        assert dr["parts"] == ["issuer", "recipient", "items"] and dr["asks"] == [] and dr["rate_label"] == "Vergi"
        r = await cl.post(f"/v1/jobs/{iid}/document", json={
            "save_issuer": False, "recipient": {"name": "Deniz Market"}, "rate_label": "KDV", "included": True,
            "items": [{"name": "Danışmanlık", "qty": 1, "price": 1200, "rate": 20}]})
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        assert res["outcome"] == "prepared" and res["label"] == "Fatura hazırlandı"
        assert res["doc"]["recipient"]["name"] == "Deniz Market" and res["doc"]["total"] == "1.200 TL"
        assert [c["label"] for c in res["doc"]["calc"]] == ["Ara toplam", "KDV %20", "Toplam"]
        assert res["doc"]["number"] and res["doc"]["url"]
        with psycopg.connect(ADMIN) as c:
            st, flow = c.execute("""SELECT n.status, n.attributes ->> 'flow' FROM core.nodes n
                                     WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.name = 'fatura_kesmek'""").fetchone()
            row = c.execute("SELECT state, result ->> 'outcome' FROM core.intents WHERE id = %s", (iid,)).fetchone()
        # tek kisi istedi: islem henuz herkese acik degil ama oneren kullanicinin isi sonuca ulasti
        assert (st, flow) == ("proposed", "record") and row == ("closed", "prepared")
    finally:
        llm.set_provider(None)


def _forget(*keys):
    from app import actions

    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DELETE FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND source = 'model' AND name = ANY(%s)", (list(keys),))
    for k in keys:
        actions.current().proposed.pop(k, None)


async def _new(client):
    from app import ratelimit

    ratelimit.reset()
    client.cookies.clear()
    return await _guest(client)


def _status(key):
    with psycopg.connect(ADMIN) as c:
        return c.execute("SELECT status FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND name = %s", (key,)).fetchone()


@onayli("islem-kendiliginden")
async def test_risky_quote_action_runs_without_asking_the_owner(client):  # noqa: F811
    """Proje sahibinin karari (108): para / hukuk riskli islem sorulmadan yurur, 5 farkli kisi isteyince herkese acilir.
    Karsi tarafi kisitli bir meslekse (107) o meslegin kurali yine gecerlidir."""
    from app.llm import client as llm

    _forget("borc_tahsil_ettirmek", "sponsor_bulmak")
    q = {"akis": "quote", "sorular": [{"id": "tutar", "soru": "Ne kadar?"}], "risk": "money"}
    try:
        llm.set_provider(Scripted({**q, "label": "Sponsor bulmak", "tanim": "etkinlige sponsor bulmak", "karsi": "firmalardan", "sonuc": "Sponsor bulundu"}))
        for n in range(5):
            cl = await _new(client)
            r = (await cl.post("/v1/chat", json={"message": "etkinliğimize sponsor bulmak istiyorum"})).json()
            d = (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()
            assert d["route"] == "sponsor_bulmak" and "yönetici" not in r["reply"]
            assert _status("sponsor_bulmak") == ("active" if n == 4 else "proposed",)
        assert any("Sponsor bulundu" in str(x) for x in d["equation"].values()), d["equation"]

        llm.set_provider(Scripted({**q, "label": "Borç tahsil ettirmek", "tanim": "alacagi tahsil edecek kisi bulmak", "karsi": "avukatlardan"}))
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "alacağımı tahsil ettirmek istiyorum"})).json()
        m = (await cl.get(f"/v1/jobs/{r['intent_id']}/match")).json()
        assert m["visibility"]["closed"]
    finally:
        llm.set_provider(None)
        _forget("borc_tahsil_ettirmek", "sponsor_bulmak")


@onayli("islem-kendiliginden")
async def test_closed_area_waits_and_the_need_goes_on(client):  # noqa: F811
    """Ise alim ve bagis izin ister: site araci olmaz, islem kaydedilip bekler. Kisi geri cevrilmez: is adim adim yurur, izin bir adim olur (137)."""
    from app.llm import client as llm

    _forget("personel_bulmak")
    llm.set_provider(Scripted({"label": "Personel bulmak", "akis": "listing", "tanim": "dukkana calisan bulmak", "alan": "ise_alim",
                               "sorular": [{"id": "is", "soru": "Hangi iş için?"}], "risk": "normal"}))
    try:
        for _ in range(6):      # kac kisi isterse istesin kendiliginden acilmaz
            cl = await _new(client)
            r = (await cl.post("/v1/chat", json={"message": "dükkanıma personel bulmak istiyorum"})).json()
        j = (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()
        assert j["phase"] == "steps" and not j["listed"] and _status("personel_bulmak") == ("proposed",)
    finally:
        llm.set_provider(None)
        _forget("personel_bulmak")


async def test_same_meaning_uses_the_existing_action(client):  # noqa: F811
    from app.llm import client as llm

    class Twin(Scripted):
        async def complete_json(self, system, user, *, purpose):
            if purpose != "action_same":
                return await super().complete_json(system, user, purpose=purpose)
            var = json.loads(user)["var"]
            return LLMResult(text=json.dumps({"ayni": next((x["no"] for x in var if x["ad"] == "Aidat toplamak"), None)}), provider="scripted", model="scripted")

    _forget("aidat_toplamak", "aidat_almak")
    p = {"akis": "plan", "tanim": "komsulardan aidat toplamak", "sorular": [{"id": "kimler", "soru": "Kimlerden?"}], "risk": "money", "sonuc": "Aidat toplandı"}
    try:
        for label in ("Aidat toplamak", "Aidat almak"):
            llm.set_provider(Twin({**p, "label": label}))
            cl = await _new(client)
            r = (await cl.post("/v1/chat", json={"message": f"apartman için {label.lower()} istiyorum"})).json()
            assert (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()["route"] == "aidat_toplamak"
        assert _status("aidat_almak") is None
    finally:
        llm.set_provider(None)
        _forget("aidat_toplamak", "aidat_almak")


@onayli("islem-kendiliginden")
async def test_action_closes_with_its_own_result(client):  # noqa: F811
    from app.llm import client as llm

    _forget("dilekce_yazmak")
    llm.set_provider(Scripted({"label": "Dilekçe yazmak", "akis": "record", "tanim": "bir kuruma dilekce yazmak", "risk": "legal", "belge": "Dilekçe",
                               "sorular": [{"id": "alici", "soru": "Kime?"}, {"id": "kdv", "soru": "Acil mi?"}], "sonuc": "Dilekçe hazır"}))
    try:
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "belediyeye dilekçe yazmak istiyorum"})).json()
        iid = r["intent_id"]
        r = (await cl.post("/v1/cards/answer", json={"card_id": r["card"]["card_id"], "answers": {"kdv": {"value": "dahil"}}})).json()
        r = await cl.post("/v1/cards/answer", json={"card_id": r["card"]["card_id"], "action": "confirm", "answers": {"ok": {"value": True}}})
        assert r.status_code == 200, r.text
        with psycopg.connect(ADMIN) as c:
            got = c.execute("SELECT result ->> 'label', result ->> 'outcome' FROM core.intents WHERE id = %s", (iid,)).fetchone()
        if got[0] is None:      # belge formu acildiysa oradan kesilir
            r = await cl.post(f"/v1/jobs/{iid}/document", json={"save_issuer": False, "recipient": {"name": "Belediye"}, "items": []})
            assert r.status_code == 200, r.text
            with psycopg.connect(ADMIN) as c:
                got = c.execute("SELECT result ->> 'label', result ->> 'outcome' FROM core.intents WHERE id = %s", (iid,)).fetchone()
        assert got == ("Dilekçe hazır", "prepared") and "Dilekçe hazır" in r.text
    finally:
        llm.set_provider(None)
        _forget("dilekce_yazmak")


async def test_ledger_step_is_refused_by_the_database(client):  # noqa: F811
    cl = await _new(client)
    await cl.post("/v1/chat", json={"message": "evimi boyatmak istiyorum"})
    from psycopg.types.json import Jsonb

    from app.agent import actionbuild

    k, a = actionbuild.build({"label": "Deneme satmak", "akis": "listing", "sorular": ["Ne?"], "risk": "money"})
    a["steps"].append({"id": "pay", "primitive": "ledger"})
    with psycopg.connect(ADMIN) as c:
        who = c.execute("SELECT owner_id FROM core.intents LIMIT 1").fetchone()
        assert who
        c.execute("SELECT set_config('app.owner_id', %s, true)", (str(who[0]),))
        try:
            c.execute("SELECT * FROM core.action_need(%s, %s)", (k, Jsonb(a)))
            raise AssertionError("ucret adimi kabul edildi")
        except psycopg.errors.InvalidParameterValue as e:
            assert "deftere" in str(e)


async def test_refused_proposal_keeps_the_models_question(client):  # noqa: F811
    """Eksik oneri (sorusuz) islem kurmaz; modelin sorusu kalir, neden kayda yazilir."""
    from app.llm import client as llm

    llm.set_provider(Scripted({"label": "Fatura", "akis": "record", "sorular": [], "risk": "normal"}))
    try:
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "fatura"})).json()
        assert r["card"]["provenance"]["source"] == "model" and "bağlayamadım" not in r["reply"]
        with psycopg.connect(ADMIN) as c:
            ev = c.execute("""SELECT payload ->> 'reason' FROM core.events WHERE intent_id = %s
                               AND kind = 'action_need_refused'""", (r["intent_id"],)).fetchone()
        assert ev == ("soru yok",)
    finally:
        llm.set_provider(None)


def test_record_confirm_card_speaks_of_the_document_not_quotes():
    """Belge isinin ozet karti (tutarsiz belge): katalogdaki eski "ozet belge / teklif istenmez" metni yerine
    belgenin hazirlanip kesilecegi soylenir; hicbir bilgi "paylasilir" degildir."""
    from datetime import timedelta
    from uuid import uuid4

    from app.cards import core_cards

    card = core_cards.confirm_card(uuid4(), "personal", [{"label": "Konu", "value": "Kira", "shared": True}],
                                   timedelta(hours=1), solo=True)
    text = json.dumps(card.model_dump(mode="json"), ensure_ascii=False)
    assert "kesersin" in text and "teklif" not in text and "ilan" not in text
    assert not card.components[-1].summary_fields[0]["shared"]
