"""Belge (062): belge akisindaki is, onaydan sonra numarali ve degismez bir belge keser.

Hesabi cekirdek yapar (model degil): hangi cevabin tutar, adet, oran oldugunu islemin sorusu soyler. Belge
yalniz iptal edilir; sahibi okuma baglantisi acar, yenisi eskisini gecersiz kilar.
"""
import json

import psycopg
import pytest

from app import documents
from app.llm.base import LLMResult
from tests.test_flow_db import ADMIN, _guest, client, pytestmark  # noqa: F401

MAKBUZ = {"label": "Makbuz kesmek", "akis": "record", "belge": "Makbuz",
          "tanim": "bir musteriye yapilan is icin makbuz hazirlamak",
          "sorular": [{"id": "alici", "soru": "Kime kesilecek?", "tur": "metin"},
                      {"id": "birim", "soru": "Birim fiyat ne kadar?", "tur": "tutar"},
                      {"id": "adet", "soru": "Kaç adet?", "tur": "adet"},
                      {"id": "kdv", "soru": "KDV oranı?", "tur": "oran", "yon": "ekle"},
                      {"id": "dahil", "soru": "Fiyata KDV dahil mi?", "tur": "dahil"}],
          "risk": "money"}

_YESNO = [{"id": "evet", "label": "Evet"}, {"id": "hayir", "label": "Hayır"}]


class Scripted:
    """Tur 1: new_action + alici, birim fiyat, adet. Tur 2: oran ve dahil mi. Tur 3: hazir."""
    name, tier = "scripted", 3

    def __init__(self):
        from app.llm.fake import FakeProvider
        self.fake, self.n = FakeProvider(), 0

    async def complete_json(self, system, user, *, purpose):
        if purpose != "converse":
            return await self.fake.complete_json(system, user, purpose=purpose)
        ctx = json.loads(user.split("\n\nOnceki cikti")[0])
        self.n += 1
        nxt = [{"id": "next", "kind": "submit", "label": "Devam"}]
        if not ctx.get("niyet"):
            out = {"reply": "Makbuz için birkaç bilgi alayım.", "kind": "new_action", "goal_summary": "Makbuz kesmek",
                   "yeni_islem": MAKBUZ, "card": {"title": "Makbuz", "actions": nxt, "components": [
                       {"type": "text", "id": "alici", "label": "Kime kesilecek?", "required": False, "max_len": 120},
                       {"type": "number", "id": "birim", "label": "Birim fiyat ne kadar?", "required": True, "unit": "TL"},
                       {"type": "number", "id": "adet", "label": "Kaç adet?", "required": True}]}}
        elif len(ctx["cevaplar"]) < 5:
            out = {"reply": "Vergi bilgisi kaldı.", "kind": ctx["niyet"], "goal_summary": "Makbuz kesmek",
                   "card": {"title": "Vergi", "actions": nxt, "components": [
                       {"type": "single_select", "id": "kdv", "label": "KDV oranı?", "required": True,
                        "allow_other": False, "options": [{"id": "k10", "label": "%10"}, {"id": "k20", "label": "%20"}]},
                       {"type": "single_select", "id": "dahil", "label": "Fiyata KDV dahil mi?", "required": True,
                        "allow_other": False, "options": _YESNO}]}}
        else:
            out = {"reply": "Tamam.", "kind": ctx["niyet"], "goal_summary": "Makbuz kesmek", "ready": True, "card": None}
        return LLMResult(text=json.dumps(out, ensure_ascii=False), provider="scripted", model="scripted")


def test_numbers_and_answers_become_calc_items():
    p = documents.parse_number
    assert [p("1.500"), p("1.500,50"), p("1500.5"), p("%20"), p("20 TL"), p("5 bin"), p("1,5"), p(1200)] == \
        [1500, 1500.5, 1500.5, 20, 20, 5000, 1.5, 1200]
    assert p("yok") is None and p(True) is None
    spec = {"measures": {"birim": "money", "kdv": "rate_add", "dahil": "included"}}
    cons = {"answers": [
        {"id": "yol", "label": "Ne yapalım?", "value": "Kesmek", "decides": True},
        {"id": "alici", "label": "Kime?", "value": "Deniz Market", "type": "text"},
        {"id": "birim", "label": "Birim fiyat?", "value": "1500 TL", "raw": 1500, "type": "number"},
        {"id": "kdv", "label": "KDV oranı?", "value": "%20", "raw": "k20", "type": "single_select"},
        {"id": "dahil", "label": "KDV dahil mi?", "value": "Hayır", "raw": "hayir", "type": "single_select"},
        {"id": "pay", "label": "Pay?", "value": "10 %", "raw": 10, "type": "number"},   # olcu yok: birimden oran
        {"id": "not", "label": "Not?", "value": "Geçildi", "type": "text"}]}
    fields, amounts, included = documents.compose(cons, spec)
    assert fields == [{"label": "Kime", "value": "Deniz Market"}, {"label": "KDV dahil", "value": "Hayır"}]
    assert amounts == [{"label": "Birim fiyat", "m": "money", "v": 1500.0}, {"label": "KDV oranı", "m": "rate_add", "v": 20.0},
                       {"label": "Pay", "m": "rate_add", "v": 10.0}]
    assert included is False
    # tanimda olcu yok (baska id'lerle sorulmus): "%18" oran, "... dahil mi?" dahil bilgisi olur
    _, am2, inc2 = documents.compose({"answers": [
        {"id": "t", "label": "Tutar?", "value": "100 TL", "raw": 100, "type": "number"},
        {"id": "o", "label": "Vergi oranı?", "value": "%18", "raw": "o18", "type": "single_select"},
        {"id": "d", "label": "Vergi dahil mi?", "value": "Evet, dahil", "raw": "e", "type": "single_select"}]}, {})
    assert [x["m"] for x in am2] == ["money", "rate_add"] and inc2 is True
    # oran sorusuna sayisiz "KDV hariç" cevabi: dahil bilgisi olur, oran adi sayili cevaptan gelir
    cons3 = {"answers": [{"id": "k", "label": "KDV dahil mi?", "value": "KDV hariç", "type": "single_select"},
                         {"id": "o", "label": "KDV oranı?", "value": "%20", "type": "single_select"}]}
    sp3 = {"measures": {"k": "rate_add", "o": "rate_add"}}
    f3, am3, inc3 = documents.compose(cons3, sp3, {"parts": ["items"]})
    assert f3 == [] and inc3 is False and am3 == [{"label": "KDV oranı", "m": "rate_add", "v": 20.0}]
    assert documents.rate_label(cons3, sp3) == "KDV"
    assert documents.tl(360000) == "3.600 TL" and documents.tl(-9050) == "-90,50 TL"


async def test_record_job_issues_a_numbered_immutable_document(client):  # noqa: F811
    from app.llm import client as llm

    llm.set_provider(Scripted())
    try:
        cl = await _guest(client)
        r = (await cl.post("/v1/chat", json={"message": "makbuz kesmem lazım"})).json()
        # tutarli belge (065): soru-cevap ve ozet karti yok; ilk ekran ayrintili form
        iid = r["intent_id"]
        assert r["card"] is None and "formda" in r["reply"]
        assert (await cl.get(f"/v1/jobs/{iid}")).json()["phase"] == "doc_draft"
        dr = (await cl.get(f"/v1/jobs/{iid}/document-draft")).json()
        assert dr["title"] == "Makbuz" and dr["parts"] == ["issuer", "recipient", "items"]
        assert dr["rate_label"] == "KDV" and dr["items"] == [] and dr["currencies"][0] == "TRY"
        # kalem / oran / dahil sorulari formun parcalarinda; geri kalan soru formda alan olarak sorulur
        assert [(a["id"], a["label"], a["kind"]) for a in dr["asks"]] == [("alici", "Kime kesilecek", "text")]
        r = await cl.post(f"/v1/jobs/{iid}/document", json={
            "save_issuer": False, "answers": {"alici": "Deniz Market", "uydurma": "x"},
            "items": [{"name": "Boya işi", "qty": 2, "price": 1500, "rate": 20}]})
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        doc = res["doc"]
        assert res["outcome"] == "prepared" and doc["title"] == "Makbuz"
        # 1500 x 2 = 3000; KDV %20 = 600; toplam 3600 (cekirdek hesaplar)
        assert doc["total"] == "3.600 TL" and doc["total_kurus"] == 360000
        assert [c["label"] for c in doc["calc"]] == ["Ara toplam", "KDV %20", "Toplam"]
        assert doc["fields"] == [{"label": "Kime kesilecek", "value": "Deniz Market"}]   # formda sorulmayan id atilir
        assert doc["words"] == "Yalnız üç bin altı yüz Türk lirası"
        assert doc["note"] and "resmî" in doc["note"]            # para riskli islem: yasal belge degildir notu
        assert "Makbuz kesildi" in r.json()["reply"] and doc["number"] in r.json()["reply"]
        token = doc["url"].rsplit("/b/", 1)[1]

        # Belgelerim ve oturumsuz okuma
        lst = (await cl.get("/v1/documents")).json()["documents"]
        assert lst[0]["number"] == doc["number"] and lst[0]["linked"]
        anon = (await client.get(f"/v1/b/{token}")).json()
        assert anon["total"] == "3.600 TL" and "id" not in anon and "intent_id" not in anon

        # degismez: dogrudan guncelleme reddedilir; ayni is ikinci belge kesmez
        with psycopg.connect(ADMIN) as c:
            with pytest.raises(psycopg.errors.InvalidParameterValue):
                c.execute("UPDATE core.documents SET total_kurus = 1 WHERE id = %s", (lst[0]["id"],))
            c.rollback()
            owner = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
            c.execute("SELECT set_config('app.owner_id', %s, false)", (str(owner),))
            again = c.execute("SELECT core.doc_issue(%s, 'makbuz_kesmek', 'X belge', '[]', '[]', false, NULL)",
                              (iid,)).fetchone()[0]
            assert str(again) == lst[0]["id"]

        # yeni baglanti eskisini kapatir; iptal geri alinmaz, belge "iptal" gorunur
        r = (await cl.post(f"/v1/documents/{lst[0]['id']}/link")).json()
        assert (await client.get(f"/v1/b/{token}")).status_code == 404
        token2 = r["url"].rsplit("/b/", 1)[1]
        v = (await cl.post(f"/v1/documents/{lst[0]['id']}/void", json={"reason": "Yanlış tutar"})).json()
        assert v["voided"] and v["void_reason"] == "Yanlış tutar"
        assert (await client.get(f"/v1/b/{token2}")).json()["voided"] is True
        # baskasi bu belgeyi goremez
        other = await _guest(client)
        assert (await other.get(f"/v1/documents/{lst[0]['id']}")).status_code == 404
    finally:
        llm.set_provider(None)


def test_old_definition_without_measures_is_refined_only_by_its_sole_proposer():
    """062'den once onerilmis olcusuz belge tanimi, yalniz onu oneren tek kisi kullaniyorsa yenilenir."""
    import uuid

    key = "deneme_belgesi_" + uuid.uuid4().hex[:8]
    old = {"label": "Deneme belgesi", "side": "demand", "entry": ["chat"], "flow": "record", "hint": "deneme",
           "risk": "normal", "order": 900, "outcomes": ["prepared", "gave_up"],
           "steps": [{"id": "tutar", "primitive": "advance", "confirm": "self", "label": "Tutar ne kadar?"},
                     {"id": "close", "primitive": "advance", "confirm": "self", "label": "Belgeyi hazırla"}]}
    new = json.loads(json.dumps(old))
    new["steps"][0]["measure"] = "money"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        a, b = [r[0] for r in c.execute(
            "SELECT id FROM core.nodes WHERE kind = 'person' AND owner_id = id ORDER BY created_at DESC LIMIT 2")]

        def need(k, owner, attrs):
            c.execute("SELECT set_config('app.owner_id', %s, false)", (str(owner),))
            return c.execute("SELECT status, attributes FROM core.action_need(%s, %s)",
                             (k, json.dumps(attrs))).fetchone()

        assert "measure" not in json.dumps(need(key, a, old)[1])
        assert need(key, a, new)[1]["steps"][0]["measure"] == "money"     # oneren tek kisi: yenilendi
        k2 = key + "_b"
        need(k2, a, old)
        need(k2, b, old)                                                   # baskasi da destekledi
        assert "measure" not in json.dumps(need(k2, a, new)[1])            # artik degismez
        c.execute("DELETE FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND name IN (%s, %s)", (key, k2))


PARTS = {**MAKBUZ, "label": "Satış faturası kesmek", "belge": "Satış faturası",
         "belge_bolumleri": ["duzenleyen", "alici", "kalemler"],
         "sorular": [{"id": "alici", "soru": "Kime kesilecek?", "tur": "alici"},
                     {"id": "birim", "soru": "Birim fiyat ne kadar?", "tur": "tutar"},
                     {"id": "adet", "soru": "Kaç adet?", "tur": "adet"},
                     {"id": "kdv", "soru": "KDV oranı?", "tur": "oran", "yon": "ekle"},
                     {"id": "dahil", "soru": "Fiyata KDV dahil mi?", "tur": "dahil"}]}


async def test_document_with_parties_and_items(client):  # noqa: F811
    """Taraflar ve kalemler (064): taslakta duzenleyen, alici ve birden cok kalem; hesap kalem basina oranla,
    duzenleyen bilgisi sonraki belgede gelir."""
    from app import actions
    from app.llm import client as llm

    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""DELETE FROM core.nodes WHERE owner_id IS NULL AND kind = 'action'
                      AND name = 'satis_faturasi_kesmek' AND status = 'proposed'""")
    actions.current().proposed.pop("satis_faturasi_kesmek", None)
    MAKBUZ_BAK = dict(MAKBUZ)
    MAKBUZ.clear()
    MAKBUZ.update(PARTS)
    llm.set_provider(Scripted())
    try:
        cl = await _guest(client)

        async def to_draft():
            r = (await cl.post("/v1/chat", json={"message": "satış faturası kesmem lazım"})).json()
            iid = r["intent_id"]
            assert r["card"] is None
            return iid, (await cl.get(f"/v1/jobs/{iid}/document-draft")).json()

        iid, dr = await to_draft()
        assert dr["recipient"] == {} and dr["issuer"] == {} and not dr["issuer_saved"] and dr["asks"] == []
        bad = await cl.post(f"/v1/jobs/{iid}/document", json={"issuer": {"name": "Ece Boya", "tax_id": "123"},
                                                              "items": [{"name": "Boya", "price": 10}]})
        assert bad.status_code == 422 and "10" in bad.json()["detail"]
        body = {"issuer": {"name": "Ece Boya Ltd", "tax_office": "Kadıköy", "tax_id": "1234567890",
                           "address": "Moda Cad. 1, Kadıköy", "email": "muhasebe@eceboya.example"},
                "recipient": {"name": "Deniz Market", "tax_id": "12345678901"},
                "items": [{"name": "İç cephe boyası", "qty": 2, "unit": "kova", "price": 1000},
                          {"name": "İşçilik", "qty": 1, "price": 500, "rate": 10}],
                "rate_label": "KDV", "save_issuer": True}
        r = await cl.post(f"/v1/jobs/{iid}/document", json=body)
        assert r.status_code == 200, r.text
        doc = r.json()["result"]["doc"]
        # kalem orani yazilmadiysa 0 (model oran tahmin etmez): 2 x 1000 + 500 (+%10: 50) = 2550
        assert doc["total"] == "2.550 TL"
        assert [c["label"] for c in doc["calc"]] == ["Ara toplam", "KDV %10", "Toplam"]
        assert doc["issuer"]["email"] == "muhasebe@eceboya.example" and doc["recipient"]["name"] == "Deniz Market"
        assert [(i["name"], i["amount"]) for i in doc["items"]] == [("İç cephe boyası", "2.000 TL"), ("İşçilik", "500 TL")]
        token = doc["url"].rsplit("/b/", 1)[1]
        assert (await client.get(f"/v1/b/{token}")).json()["items"][1]["rate"] == 10
        assert (await cl.post(f"/v1/jobs/{iid}/document", json=body)).status_code == 409   # is kapandi

        # ikinci belge: duzenleyen bilgisi hatirlandi; ayrintilar (065): iskonto, kesinti, doviz, vade, ek alan
        iid2, dr2 = await to_draft()
        assert dr2["issuer_saved"] and dr2["issuer"]["name"] == "Ece Boya Ltd"
        body2 = {"issuer": dr2["issuer"], "recipient": {"name": "Deniz Market"}, "rate_label": "KDV",
                 "items": [{"name": "Danışmanlık", "qty": 10, "unit": "saat", "price": 100, "rate": 20, "discount": 10}],
                 "withhold": 50, "currency": "USD", "fx_rate": 35.5, "due_on": "2099-01-01",
                 "fields": [{"label": "Sipariş no", "value": "S-42"}], "remarks": "Havale ile ödenecek."}
        bad = await cl.post(f"/v1/jobs/{iid2}/document", json=body2)
        assert bad.status_code == 422 and "vade" in bad.json()["detail"]      # vade en fazla ~3 yil
        body2["due_on"] = None
        assert (await cl.post(f"/v1/jobs/{iid2}/document", json={**body2, "currency": "XYZ"})).status_code == 422
        r = await cl.post(f"/v1/jobs/{iid2}/document", json=body2)
        assert r.status_code == 200, r.text
        d2 = r.json()["result"]["doc"]
        # 10 x 100 = 1000, iskonto %10 = 100, ara 900, KDV %20 = 180, toplam 1080, kesinti 5/10 = 90 -> 990
        assert [(c["label"], c.get("amount")) for c in d2["calc"]] == [
            ("Brüt toplam", "1.000 USD"), ("İskonto", "-100 USD"), ("Ara toplam", "900 USD"), ("KDV %20", "180 USD"),
            ("Vergiler dahil toplam", "1.080 USD"), ("KDV kesintisi (5/10)", "-90 USD"), ("Ödenecek tutar", "990 USD")]
        assert d2["words"] == "Yalnız dokuz yüz doksan ABD doları"
        assert d2["fx"] == {"rate": "35,5", "total": "35.145 TL"} and d2["items"][0]["discount"] == 10
        assert {"label": "Sipariş no", "value": "S-42"} in d2["fields"] and d2["remarks"] == "Havale ile ödenecek."
        assert "Yalnız dokuz yüz" in d2["share_text"] and "iskonto %10" in d2["share_text"]
    finally:
        MAKBUZ.clear()
        MAKBUZ.update(MAKBUZ_BAK)
        llm.set_provider(None)


def test_old_definition_questions_and_amount_in_words():
    """065: olcusu yazilmamis eski tanimin sorulari kendi sozcuklerinden olcu alir (belge formu dogrudan acilir);
    oran adi "dahil mi" ekinden arinir; yaziyla tutar."""
    g = documents._guess_measure
    assert [g("Tutar ne kadar?"), g("KDV dahil mi?"), g("KDV oranı?"), g("Kime kesilecek?"), g("Not?")] == \
        ["money", "included", "rate_add", "recipient", None]
    assert documents._rate_name("KDV dahil mi?") == "KDV" and documents._rate_name("Stopaj oranı?") == "Stopaj"
    w = documents.in_words
    assert w(1140050) == "Yalnız on bir bin dört yüz Türk lirası elli kuruş"
    assert w(100000) == "Yalnız bin Türk lirası" and w(125000000) == "Yalnız bir milyon iki yüz elli bin Türk lirası"
    assert w(99, "EUR") == "Yalnız sıfır avro doksan dokuz sent"
