"""Sozlukte olmayan islem (061): model tanimlar, cekirdek denetler, oneren kullanicinin isi hemen yurur.

"fatura kesmek" artik teklif istegine dusmez ve sonucsuz da kalmaz: model islemi belge akisiyla (record) onerir,
is modelin sorulariyla ilerler, ozet onaylaninca belge hazirlanir ve is 'Hazırlandı' sonucuyla kapanir.
"""
import json

import psycopg

from app.llm.base import LLMResult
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
        assert res["outcome"] == "prepared" and res["label"] == "Hazırlandı"
        assert res["doc"]["recipient"]["name"] == "Deniz Market" and res["doc"]["total"] == "1.200 TL"
        assert [c["label"] for c in res["doc"]["calc"]] == ["Ara toplam", "KDV %20", "Toplam"]
        assert res["doc"]["number"] and res["doc"]["url"]
        with psycopg.connect(ADMIN) as c:
            st, flow = c.execute("""SELECT n.status, n.attributes ->> 'flow' FROM core.nodes n
                                     WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.name = 'fatura_kesmek'""").fetchone()
            row = c.execute("SELECT state, result ->> 'outcome' FROM core.intents WHERE id = %s", (iid,)).fetchone()
        # hukuki riskli islem herkese kendiliginden acilmaz; oneren kullanicinin isi yine sonuca ulasti
        assert (st, flow) == ("proposed", "record") and row == ("closed", "prepared")
    finally:
        llm.set_provider(None)


async def test_risky_quote_action_waits_for_admin(client):  # noqa: F811
    """Baskalarina giden (teklif) akista para / hukuk riskli oneri yonetici onayina kadar yurumez: kaydedilir,
    kullaniciya soylenir, is yol secimine doner (teklif istegine dusmez)."""
    from app.llm import client as llm

    prop = {"label": "Borç tahsil ettirmek", "akis": "quote", "tanim": "alacagi tahsil edecek kisi bulmak",
            "sorular": [{"id": "tutar", "soru": "Alacak ne kadar?"}], "risk": "money", "karsi": "avukatlardan"}
    llm.set_provider(Scripted(prop))
    try:
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "alacağımı tahsil ettirmek istiyorum"})).json()
        assert "yönetici" in r["reply"]
        d = (await cl.get(f"/v1/jobs/{r['intent_id']}")).json()
        assert d["route"] == "unknown"
        with psycopg.connect(ADMIN) as c:
            st = c.execute("""SELECT status FROM core.nodes WHERE owner_id IS NULL AND kind = 'action'
                               AND name = 'borc_tahsil_ettirmek'""").fetchone()
        assert st == ("proposed",)
    finally:
        llm.set_provider(None)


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
