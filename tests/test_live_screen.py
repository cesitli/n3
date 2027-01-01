"""Canli ekran (app/screens/live.py): model onerir, cekirdek denetler."""
import json
import os

import httpx
import psycopg
import pytest

from app.llm.base import LLMResult
from app.screens.live import _money_guard, finalize, rules_screen
from tests.test_flow_db import _guest, client  # noqa: F401  (ortak fikstur)

CTX = {
    "is": {"baslik": "Kombi tamiri", "durum": "2 teklif geldi.", "asama": "awaiting_quotes", "rol": None,
           "yol": "request_quote", "ilerleme": 80,
           "plan": [{"adim": "Teklifleri topla", "durum": "now"}], "bilinenler": [{"k": "Ne zaman", "v": "Bugün"}],
           "bekleyen_soru": False},
    "sohbet": [],
    "kayitlar": {
        "q1": {"kind": "quote", "name": "Ahmet Usta", "amount": "1.500 ₺", "source": "doğrulanmamış", "status": "Geldi"},
        "q2": {"kind": "quote", "name": "Mehmet Usta", "amount": "2.000 ₺", "source": "doğrulanmamış", "status": "Geldi"},
        "l1": {"kind": "link", "name": "Ali Usta", "status": "Yanıt bekleniyor", "tone": "wait"},
        "s1": {"kind": "suggestion", "name": "Kombi servisi", "status": "Sunuyor", "href": "/is/abc", "fit": True},
    },
    "onerim": "q1",
    "kendi_kaydi": None,
}


def test_model_cannot_invent_prices():
    s = finalize({"layout": "side", "say": "Ortalama fiyat 1.750 ₺ civarı; en ucuzu 1.500 ₺.",
                  "inline": [], "stage": {"title": "Teklifler", "blocks": [
                      {"type": "compare", "refs": ["q1", "q2"], "highlight": "q1"},
                      {"type": "stats", "items": [{"value": "3.000 TL", "label": "piyasa"}]}]}}, CTX, by="model")
    assert "1.750" not in s["say"] and "1.500 ₺" in s["say"]   # yalniz esnafin teklifindeki tutar kalir
    assert s["stage"]["blocks"][1]["items"][0]["value"] == "teklif bekleniyor"
    # tutari uydurulan cumle butunuyle duser, ortasi bos cumle kalmaz
    f = lambda t: _money_guard(t, {"1500"})      # noqa: E731
    assert f("1 teklif geldi. En düşük teklif 900 TL.") == "1 teklif geldi." and f("En düşük teklif 900 TL.") == "Teklif bekleniyor."


def test_recommendation_is_core_not_model():
    # model q2'yi one cikarmak istese de "Önerim" cekirdegin onerisidir (q1)
    s = finalize({"layout": "side", "stage": {"title": "X", "blocks": [
        {"type": "compare", "refs": ["q1", "q2"], "highlight": "q2"}]}}, CTX, by="model")
    assert s["stage"]["blocks"][0]["highlight"] == "q1"
    s = finalize(rules_screen(CTX), CTX, by="rules")
    comp = next(b for b in s["stage"]["blocks"] if b["type"] == "compare")
    assert comp["highlight"] == "q1"


def _buttons(raw, editable=True):
    ctx = {**CTX, "is": {**CTX["is"], "duzenlenebilir": editable}, "kendi_kaydi": {"title": "Ev", "url": "/is/benim"}}
    s = finalize({"inline": [{"type": "actions", "buttons": raw}]}, ctx, by="model")
    return s and s["inline"][0]["buttons"]


def test_button_does_what_it_says():
    # "düzenle" yazan dugme kaydi gosteren sayfaya gitmez; duzenleme formunu acar
    assert _buttons([{"label": "Talebi düzenle", "href": "/is/benim"}]) == [
        {"label": "Talebi düzenle", "do": "edit", "primary": False}]
    assert _buttons([{"label": "Bilgilerimi düzenle", "say": "Düzenlemek istiyorum"}])[0]["do"] == "edit"
    assert _buttons([{"label": "Oda sayısını değiştir", "do": "edit"}])[0]["do"] == "edit"
    # duzenlenemeyen iste: kayda giden dugme "Kaydı aç" olur, hedefi olmayan dugme duser
    b = _buttons([{"label": "Talebi düzenle", "href": "/is/benim"}, {"label": "Düzenle", "do": "edit"}], editable=False)
    assert [(x["label"], x["href"]) for x in b] == [("Kaydı aç", "/is/benim")]
    assert _buttons([{"label": "Düzenle", "do": "edit"}], editable=False) is None
    assert "do" not in _buttons([{"label": "Buluşma düzenleniyor mu?", "say": "Buluşma ne oldu?"}])[0]


def test_people_and_quotes_come_from_data_only():
    s = finalize({"layout": "side", "stage": {"title": "X", "blocks": [
        {"type": "compare", "refs": ["q1", "q9"], "highlight": "q9"},            # q9 yok
        {"type": "people", "refs": ["s1", "q1", "x1"]},                          # q1 kisi kartina girmez
        {"type": "people", "refs": ["s7"]}]}}, CTX, by="model")                  # tamamen uydurma: duser
    comp, people = s["stage"]["blocks"]
    assert [r["name"] for r in comp["rows"]] == ["Ahmet Usta"] and comp["rows"][0]["amount"] == "1.500 ₺"
    assert comp["highlight"] == "q1"   # modelin q9 isareti yok sayilir; oneri cekirdekten
    assert [p["name"] for p in people["items"]] == ["Kombi servisi"] and people["items"][0]["href"] == "/is/abc"
    assert len(s["stage"]["blocks"]) == 2


def test_buttons_only_say_or_known_internal_links():
    s = finalize({"layout": "inline", "inline": [{"type": "actions", "buttons": [
        {"label": "Ödeme yap", "href": "/odeme"},                 # baglamda yok: duser
        {"label": "Kaydı aç", "href": "/is/abc"},
        {"label": "Dış site", "href": "https://kotu.example"},  # site disi: blok gecersiz olur
    ]}, {"type": "actions", "buttons": [{"label": "Bunu seçmek istiyorum", "say": "Ahmet Usta'yı seçmek istiyorum"}]}]},
        CTX, by="model")
    assert len(s["inline"]) == 1 and s["inline"][0]["buttons"][0]["say"]


def test_unknown_blocks_and_markup_dropped():
    s = finalize({"layout": "full", "inline": [{"type": "iframe", "src": "x"}, {"type": "note", "text": "<b>x</b>"},
                                               {"type": "note", "text": "Teklifleri bekliyorum."}]}, CTX, by="model")
    assert s["inline"] == [{"type": "note", "text": "Teklifleri bekliyorum.", "tone": "info"}]
    assert s["layout"] == "inline"   # sahne yoksa genis yerlesim olmaz
    assert finalize({"layout": "side", "inline": [], "stage": None}, CTX, by="model") is None


def test_rules_screen_uses_real_records():
    s = finalize(rules_screen(CTX), CTX, by="rules")
    types = [b["type"] for b in s["stage"]["blocks"]]
    assert types[0] == "stats" and "compare" in types and "people" in types
    assert s["layout"] == "full"


# ---------------------------------------------------------------------------
# Uctan uca: gercek veritabani (N3_TEST_ADMIN_URL)
# ---------------------------------------------------------------------------
ADMIN = os.environ.get("N3_TEST_ADMIN_URL")
db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


class _Stub:
    """Ekran icin model yaniti; diger amaclar kural tabanli saglayiciya gider."""
    name, tier = "stub", 2

    def __init__(self):
        from app.llm.fake import FakeProvider
        self.fake, self.calls = FakeProvider(), 0

    async def complete_json(self, system, user, *, purpose):
        if purpose != "screen":
            return await self.fake.complete_json(system, user, purpose=purpose)
        self.calls += 1
        ctx = json.loads(user)
        assert "0532" not in user and "5324445566" not in user   # iletisim bilgisi modele gitmez
        qs = [k for k, v in ctx["kayitlar"].items() if v["kind"] == "quote"]
        out = {"layout": "side", "say": "İki teklif geldi; piyasa 5.000 ₺ civarı.",
               "inline": [{"type": "choices", "title": "Neye göre seçelim?", "options": ["Fiyat", "Hız"]}],
               "stage": {"title": "Teklifler", "blocks": [{"type": "compare", "refs": qs, "highlight": qs[0]}]}
               if qs else None,   # teklif yoksa sahne yok (kotada calisan testler teklifsiz isle gelir)
               "next": ["Ucuz olanı seç"]}
        return LLMResult(text=json.dumps(out, ensure_ascii=False), provider="stub", model="stub")


@db
async def test_screen_endpoint_with_real_quotes(client):
    cl = client
    from app.llm import client as llm
    stub = _Stub()
    llm.set_provider(stub)
    await _guest(cl)
    r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})
    intent_id, card = r.json()["intent_id"], r.json()["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "samsun-atakum", "district": "Atakum", "radius": 10}}}})
    confirm = r.json()["card"]
    await cl.post("/v1/cards/answer", json={"card_id": confirm["card_id"], "action": "confirm",
                                             "answers": {"ok": {"value": True}}})
    r = await cl.post(f"/v1/intents/{intent_id}/providers", json={"contacts": [
        {"name": "Ahmet Usta", "phone": "0532 444 55 66"}, {"name": "Veli Usta", "phone": "0532 444 55 67"}]})
    from urllib.parse import unquote
    for ln, price in zip(r.json()["links"], (1500, 1800)):
        token = unquote(ln["wa_link"]).split("buradan iletebilirsiniz: ")[1].rsplit("/q/", 1)[1]
        pc = (await cl.get(f"/q/{token}")).json()["card"]
        r2 = await cl.post(f"/q/{token}", json={"card_id": pc["card_id"],
                                                "answers": {"price": {"value": price}, "when": {"value": "today"}}})
        assert r2.status_code == 200, r2.text

    r = await cl.post(f"/v1/jobs/{intent_id}/screen", json={})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["by"] == "model" and s["layout"] == "side" and not s["cached"]
    assert "5.000" not in s["say"]                       # uydurma tutar silindi
    rows = s["stage"]["blocks"][0]["rows"]
    assert sorted(x["amount"] for x in rows) == ["1.500 ₺", "1.800 ₺"]
    assert {x["name"] for x in rows} == {"Ahmet Usta", "Veli Usta"}
    assert "0532" not in r.text

    # ayni durum: model yeniden cagrilmaz
    r = await cl.post(f"/v1/jobs/{intent_id}/screen", json={})
    assert r.json()["cached"] and stub.calls == 1

    # baskasi goremez
    async with httpx.AsyncClient(transport=cl._transport, base_url="https://test") as b:
        await _guest(b)
        assert (await b.post(f"/v1/jobs/{intent_id}/screen", json={})).status_code == 404

    with psycopg.connect(ADMIN) as c:
        n = c.execute("SELECT count(*) FROM core.llm_calls WHERE intent_id = %s AND purpose = 'screen'",
                      (intent_id,)).fetchone()[0]
        assert n == 1


def test_listing_title_from_object_not_first_sentence():
    from app.agent.match import listing_title
    first = "bisikletimi satıp telefon alacağım"
    assert listing_title("sell_asset", {"object": "bisiklet", "action": "satmak"}, first) == "Satılık bisiklet"
    assert listing_title("buy", {"object": "telefon", "action": "almak"}, first) == "Telefon aranıyor"
    assert listing_title("get_service", {"object": "kombi", "action": "tamir ettirmek"}, first) == "Kombi için usta aranıyor"
    assert listing_title("rent", {"object": "daire", "action": "kiraya vermek"}, first) == "Kiralık daire"
    assert listing_title("sell_asset", {}, first) == "Bisikletimi satıp telefon alacağım"   # nesne yoksa son care


@db
async def test_two_jobs_in_one_sentence_are_split(client):
    """'bisikletimi satip telefon alacagim': ilk is satis, telefon almak ayri is; ilan basligi cumle degil."""
    cl = await _guest(client)
    r = await cl.post("/v1/chat", json={"message": "bisikletimi satıp telefon alacağım"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert "ayrı bir iş açtım" in b["reply"]
    jobs = {j["title"]: j for j in (await cl.get("/v1/jobs")).json()["jobs"]}
    assert "Bisikletimi satmak" in jobs and "Telefon almak" in jobs
    m = (await cl.get(f"/v1/jobs/{b['intent_id']}/match")).json()
    assert m["visibility"]["preview"]["title"].startswith("Satılık bisiklet")
    # ikinci tur yeni is acmaz
    card = b["card"]
    await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "Samsun", "district": "Atakum", "radius": 10}}}})
    assert len((await cl.get("/v1/jobs")).json()["jobs"]) == 2


@db
async def test_screen_builds_do_not_use_user_quota(client, monkeypatch):
    """Ekran kurma arka plan cagrisidir: kullanicinin gunluk sinirindan sayilmaz; kendi tavani dolunca
    kullaniciya hata degil kural tabanli ekran doner."""
    cl = client
    monkeypatch.setenv("N3_GUEST_DAILY_LLM_CALLS", "10")
    monkeypatch.setenv("N3_BACKGROUND_DAILY_LLM_CALLS", "1")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.llm import client as llm
    stub = _Stub()
    llm.set_provider(stub)
    await _guest(cl)
    r = await cl.post("/v1/chat", json={"message": "Kombim arızalı, usta lazım"})
    assert r.status_code == 200, r.text
    intent_id = r.json()["intent_id"]
    used = (await cl.get("/v1/me")).json()["usage"]["used"]

    r = await cl.post(f"/v1/jobs/{intent_id}/screen", json={})
    assert r.status_code == 200 and r.json()["by"] == "model"
    r = await cl.post(f"/v1/jobs/{intent_id}/screen", json={"fresh": True})   # tavan doldu
    assert r.status_code == 200, r.text
    assert r.json()["by"] == "rules" and stub.calls == 1
    # ekran cagrisi kullanim sayacini artirmaz
    assert (await cl.get("/v1/me")).json()["usage"]["used"] == used


@db
async def test_long_message_split_keeps_every_job(client):
    """Uzun mesaj: her parca bir is ya da riza bekleyen kayit; 'satip ... almak' ikiye ayrilir;
    birlesik olabilecek is kullanicinin dokunusuyla ayrilir."""
    cl = await _guest(client)
    msg = ("hafta sonu eşimle vakit geçirmek istiyorum, ayrıca personel eksiğimiz var işe alım yapmalıyım, "
           "hammadde tedariki ve üretim ile ilgili sorunları çözmeliyim, oğluma bir telefon alacağım, "
           "öğrenim için gittiği şehirde ev kiralamam gerekiyor, ayrıca arabamı satıp yeni bir araba almak istiyorum. "
           "ayrıca belediyede meclis üyesi olarak bazı belgeleri incelemem gerekiyor")
    b = (await cl.post("/v1/chat", json={"message": msg})).json()
    m = b["multi"]
    titles = {i["title"]: i for i in m["items"]}
    assert "Arabamı satmak" in titles and "Yeni bir araba almak istiyorum" in titles
    assert len(m["items"]) + len(m["pending"]) == 8 and b["reply"].startswith("8 iş çıkardım.")
    roles = {r["key"]: r["label"] for r in m["roles"]}
    rent = next(i for i in m["items"] if "kiralamam" in i["title"])
    assert roles[rent["role"]] == "Ebeveyn"
    merged = next(i for i in m["items"] if i.get("merged"))
    r = await cl.post(f"/v1/jobs/{merged['intent_id']}/split", json={})
    assert r.status_code == 200, r.text
    assert [x["title"] for x in r.json()["items"]][0] == "Hammadde tedariki"
    assert (await cl.post(f"/v1/jobs/{merged['intent_id']}/split", json={})).status_code == 409
