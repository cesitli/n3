"""Kurumun AI vekili (046): kural katmani, veritabani gerekmez."""
import json
from pathlib import Path

from app.orgs.agent import (
    check_model_draft,
    interest_texts,
    match_item,
    order_texts,
    page_facts,
    risk_of,
    wa_url,
)

SEED = json.loads((Path(__file__).parents[1] / "db/seed/agent_skills.json").read_text())
RISKS = {k: {"label": v["label"], "words": v["words"]} for k, v in SEED["risks"].items()}
CFG = {"business_name": "Deniz Oto Yıkama", "capabilities": ["booking"], "open": "09:00", "close": "19:00",
       "days": [1, 2, 3, 4, 5, 6], "place": {"city": "Samsun", "district": "Atakum"},
       "services": [{"name": "İç dış yıkama", "price_try": 1500}, {"name": "Pasta cila"},
                    {"name": "Koltuk yıkama", "price_try": 900, "variants": [{"name": "Tekli", "price_try": 300}]}]}


def test_seed_levels_stay_below_l3():
    """Vekile geri alinamaz eylem (L3) ya da yasak (L4) verilemez; her is sozlukte."""
    assert {s["level"] for s in SEED["skills"].values()} <= {"L0", "L1", "L2"}
    for k, s in SEED["skills"].items():
        assert all(r in SEED["skills"] and r != k for r in s.get("requires", []))
    assert set(RISKS) == {"money", "legal", "health"}


def test_risk_words_from_dictionary():
    assert risk_of("Kapora istiyor musunuz?", RISKS)["key"] == "money"
    assert risk_of("Avukatım sizinle görüşecek", RISKS)["key"] == "legal"
    assert risk_of("Belimde AĞRI var", RISKS)["key"] == "health"
    assert risk_of("İç dış yıkama ne kadar?", RISKS) is None
    # kelime basindan: "fatura" eslesir, "hastane" icinde "hasta" da eslesir (kasitli: saglik once)
    assert risk_of("faturalı olsun", RISKS)["key"] == "money"
    assert risk_of("", RISKS) is None


def test_page_facts_and_item_match():
    f = page_facts(CFG, "https://x/is/1")
    assert f["name"] == "Deniz Oto Yıkama" and f["hours"] == "Pzt–Cmt 09:00–19:00" and f["where"] == "Samsun / Atakum"
    assert {"name": "Koltuk yıkama · Tekli", "price_try": 300} in f["items"]
    assert match_item(f, "koltuk yikama fiyati?")["name"] == "Koltuk yıkama"
    assert match_item(f, "İç dış yıkama yapıyor musunuz")["price_try"] == 1500
    assert match_item(f, "koltuk yıkama tekli kaç para")["price_try"] == 300
    assert match_item(f, "lastik değişimi") is None


def test_interest_reply_uses_only_page_facts():
    f = page_facts(CFG, "https://x/is/1")
    t = interest_texts(f, "İç dış yıkama ne kadar?", None)["reply"]
    assert "İç dış yıkama için liste fiyatımız 1.500 TL" in t and "Pzt–Cmt 09:00–19:00" in t and "https://x/is/1" in t
    t = interest_texts(f, "Pasta cila var mı?", None)["reply"]
    assert "Pasta cila hizmetimiz var." in t and "TL" not in t      # fiyat yazilmamissa fiyat yok
    t = interest_texts(f, "Kapora ne kadar?", {"key": "money", "label": "Para"})["reply"]
    assert "dönecek" in t and "TL" not in t and "https" not in t


def test_model_draft_checks_numbers_links_and_contact():
    src = json.dumps({"isletme": {"sunulanlar": [{"ad": "İç dış yıkama", "fiyat": "1.500 TL"}], "saatler": "09:00–19:00"},
                      "musteri_notu": "2 araç için"}, ensure_ascii=False)
    ok = {"taslak": "Merhaba, iç dış yıkama 1.500 TL. 2 araç için de yardımcı oluruz, 09:00–19:00 arası açığız."}
    assert check_model_draft(ok, src) == ok["taslak"]
    assert check_model_draft({"taslak": "Merhaba, size özel 1.200 TL yaparız, hemen gelin."}, src) is None   # uydurma
    assert check_model_draft({"taslak": "Merhaba, bilgi için www.ornek.com adresine bakın lütfen."}, src) is None
    assert check_model_draft({"taslak": "Merhaba, bize 0532 111 22 33 numarasından ulaşabilirsiniz."}, src) is None
    assert check_model_draft({"taslak": "kısa"}, src) is None
    assert check_model_draft({"ozet": "yanlis alan"}, src) is None and check_model_draft(None, src) is None


def test_order_texts_and_whatsapp_link():
    o = {"contact": {"name": "Fatma"}, "items": [{"name": "Şampuan", "qty": 2}], "total_try": 240,
         "delivery": {"label": "Gelip alma"}}
    t = order_texts(o, {"name": "X"})
    assert t["approve"] == "Merhaba Fatma, siparişinizi onayladık: 2 × Şampuan. Toplam 240 TL. Teslim: Gelip alma."
    assert "maalesef" in t["decline"]
    assert wa_url("+905321112233", "Merhaba Fatma") == "https://wa.me/905321112233?text=Merhaba%20Fatma"
    assert wa_url(None, "x") is None
