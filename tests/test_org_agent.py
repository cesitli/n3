"""Kurumun AI vekili (046): kural katmani, veritabani gerekmez."""
import json
from pathlib import Path

from app.orgs.agent import (
    bargain_offer,
    bargain_texts,
    check_model_draft,
    customer_price,
    interest_texts,
    match_item,
    order_texts,
    page_facts,
    risk_of,
    signal_of,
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
    assert match_item(f, "Koltuk yıkamada indirim var mı")["name"] == "Koltuk yıkama"     # Turkce ek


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


def test_bargain_signals_from_dictionary():
    """Pazarlik ifadeleri sozlukte; para riskinden ayri (indirim artik para kelimesi degil)."""
    sig = SEED["signals"]
    assert set(sig) == {"bargain"} and "pazarlik" in SEED["skills"]
    assert SEED["skills"]["pazarlik"]["level"] == "L1" and "taslak" in SEED["skills"]["pazarlik"]["requires"]
    for note in ("Son fiyat nedir?", "İndirim olur mu", "kaça olur abi", "biraz iner mi", "Fiyatı kırar mısınız",
                 "daha uygun olur mu", "PAZARLIK payı var mı"):
        assert signal_of(note, sig, "bargain"), note
        assert risk_of(note, RISKS) is None, note
    for note in ("Saç kesimi ne kadar?", "Cumartesi açık mısınız", ""):
        assert not signal_of(note, sig, "bargain"), note
    assert not signal_of("son fiyat", sig, "yok")


def test_customer_price():
    assert customer_price("400 olur mu?", 450) == 400
    assert customer_price("1.200 TL'ye yapar mısınız", 1500) == 1200
    assert customer_price("2 bin olur mu", 2500) == 2000
    assert customer_price("300 ya da 350", 450) is None         # iki aday: tahmin yok
    assert customer_price("saat 14:30'da gelirim", 450) is None  # makul aralik disi
    assert customer_price("indirim olur mu", 450) is None


def test_bargain_offer_never_below_floor():
    assert bargain_offer(450, 380, 400) == ("accept", 400)
    assert bargain_offer(450, 380, None) == ("counter", 410)
    assert bargain_offer(450, 380, 300) == ("counter", 410)
    assert bargain_offer(450, 445, 300) == ("counter", 445)      # yuvarlama siniri asmaz
    assert bargain_offer(450, 450, 300) == ("hold", 450)         # sinir = liste: indirim yok
    assert bargain_offer(450, 380, 500) == ("accept", 450)     # listeden fazlasi alinmaz
    for lst in range(100, 3000, 37):
        for fl in range(0, lst + 1, 53):
            for asked in (None, 0, fl - 1, fl, lst - 1):
                k, off = bargain_offer(lst, fl, asked)
                assert fl <= off <= lst or (k == "hold" and off == lst)


def test_bargain_texts():
    f = page_facts(CFG, "https://x/is/1")
    t = bargain_texts(f, "İç dış yıkama", 1500, "counter", 1350)["reply"]
    assert "liste fiyatımız 1.500 TL" in t and "1.350 TL yapabiliriz" in t and "https://x/is/1" in t
    assert "1.400 TL olur" in bargain_texts(f, "İç dış yıkama", 1500, "accept", 1400)["reply"]
    assert "indirim yapamıyoruz" in bargain_texts(f, "İç dış yıkama", 1500, "hold", 1500)["reply"]
