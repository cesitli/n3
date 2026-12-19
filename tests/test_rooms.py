"""Is sohbeti (036): kural katmani, hazir cevaplar ve vekil ozetinin denetimi (veritabani gerekmez)."""
from app import rooms


def test_scan_finds_contact_and_payment_patterns():
    assert rooms.scan("Beni 0532 111 22 33'ten ara") == ["phone"]
    assert rooms.scan("+90 (532) 111-22-33") == ["phone"]
    assert rooms.scan("mail: usta@ornek.com") == ["email"]
    assert set(rooms.scan("Kapora için IBAN: TR12 0006 1005 1978 6457 8413 26")) == {"iban", "prepay"}
    assert rooms.scan("Ayrıntı için www.ornek-site.com bak") == ["link"]
    assert rooms.scan("önce 500 TL ön ödeme lazım") == ["prepay"]


def test_scan_leaves_ordinary_messages_alone():
    # tutar, saat ve model numarasi telefon sayilmaz
    for t in ("1.250 TL olur, yarın 10:00'da gelirim", "Demirdöküm F28 yazıyor", "Toplam 15000 TL",
              "Kombi 2019 model, 24 kW"):
        assert rooms.scan(t) == [], t


def test_sender_is_asked_once_for_contact_info_not_blocked():
    w = rooms.sender_warning(["phone"])
    assert w["code"] == "contact" and "Numaramı paylaş" in w["text"]
    assert rooms.sender_warning(["iban"])["code"] == "iban"
    assert rooms.sender_warning(["link"]) is None and rooms.sender_warning([]) is None


def test_reader_sees_warning_strip():
    assert "Platform para tutmaz" in rooms.reader_warning(["prepay"])
    assert "bağlantı" in rooms.reader_warning(["link"])
    assert rooms.reader_warning(None) is None


def _feed(items, *, open_=True, match=None):
    return {"open": open_, "counterpart": "Mehmet Tesisat", "items": items, "match": match}


def test_chips_come_from_what_is_missing():
    q = {"type": "quote", "side": "provider", "price": "1.250 TL", "when": None}
    c = rooms.chips(_feed([q]), "requester")
    texts = [x["text"] for x in c]
    assert texts[0] == "Ne zaman başlayabilirsin?" and c[0]["by"] == "vekil"
    assert "Malzeme ya da parça fiyata dahil mi?" in texts
    # sorulmus soru tekrar onerilmez
    asked = _feed([q, {"type": "msg", "side": "requester", "text": "Malzeme ya da parça fiyata dahil mi?"}])
    assert "Malzeme ya da parça fiyata dahil mi?" not in [x["text"] for x in rooms.chips(asked, "requester")]
    assert rooms.chips(_feed([], open_=False), "requester") == []
    assert rooms.chips(_feed([]), "requester")[0]["text"] == "Teklif verebilir misin?"
    assert len(rooms.chips(_feed([q]), "provider")) <= 4


def test_rules_summary_uses_only_the_record():
    match = {"current": "agree", "steps": [{"id": "agree", "label": "Anlaşma", "confirm": "both",
                                            "requester": True, "provider": False, "done": False}]}
    s = rooms.rules_summary(_feed([
        {"type": "quote", "side": "provider", "price": "1.250 TL", "when": "Bugün"},
        {"type": "msg", "side": "requester", "text": "Parça çıkarsa ne kadar?"},
    ], match=match))
    assert s["by"] == "rules"
    assert "1.250 TL teklif verdi, başlama: bugün." in s["summary"]
    assert "“Anlaşma”, Mehmet Tesisat tarafının onayı bekleniyor" in s["summary"]
    assert s["questions"] == ["Parça çıkarsa ne kadar?"]


def test_model_summary_may_not_invent_numbers():
    src = '{"yazisma": [{"kim": "karsi_taraf", "metin": "1.250 TL olur"}]}'
    ok = rooms.check_model_summary({"ozet": "Usta 1.250 TL dedi, parça belli değil.", "acik_sorular": ["Parça?"]}, src)
    assert ok and ok["by"] == "model"
    # yazismada olmayan bir tutar: model ozeti atilir, kural ozeti kullanilir (Anayasa 17.1)
    assert rooms.check_model_summary({"ozet": "Usta 1.100 TL'ye iner gibi görünüyor.", "acik_sorular": []}, src) is None
    assert rooms.check_model_summary({"ozet": "kısa"}, src) is None
    assert rooms.check_model_summary(None, src) is None


def test_wa_nudge_has_no_number():
    u = rooms.wa_nudge("Ahmet Usta", "https://test/q/abc")
    assert u.startswith("https://wa.me/?text=") and "Ahmet" in u
