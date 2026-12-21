"""Vekil plani ve is karti: cekirdek kurallari (veritabani gerekmez)."""
from app.agent.jobs import _known, plan_steps, status_line


def _st(steps):
    return [s["status"] for s in steps]


def test_plan_follows_phase():
    assert _st(plan_steps("collect", 0, 0, "get_service")) == ["done", "now", "next", "next", "next"]
    assert _st(plan_steps("confirm", 0, 0, "get_service")) == ["done", "done", "now", "next", "next"]
    assert _st(plan_steps("pick_providers", 0, 0, "get_service")) == ["done", "done", "done", "now", "next"]
    assert _st(plan_steps("awaiting_quotes", 3, 0, "get_service")) == ["done", "done", "done", "done", "now"]


def test_plan_wording_by_route_and_quotes():
    sell = [s["label"] for s in plan_steps("collect", 0, 0, "sell_asset")]
    assert sell[3] == "İlan ücretini öde" and "İlanını yayınla" in sell[4]   # ucret yayindan once (sozlukten, 072)
    assert "kişilerden" in plan_steps("collect", 0, 0, "rent")[3]["label"]
    assert "ustalardan" in plan_steps("collect", 0, 0, "get_service")[3]["label"]
    assert plan_steps("awaiting_quotes", 2, 2, "get_service")[-1]["label"].startswith("2 teklif")


def test_status_line():
    assert status_line("awaiting_quotes", 3, 0).startswith("3 bağlantı")
    assert status_line("awaiting_quotes", 3, 1) == "1 teklif geldi."
    assert "eksik" in status_line("collect", 0, 0)


def test_known_answers_then_model_facts_as_proposals():
    cons = {"answers": [{"id": "a", "label": "Oda sayısı", "value": "3", "shared": True},
                        {"id": "b", "label": "Not", "value": "", "shared": False}],
            "facts": {"oda_sayısı": "3", "semt": "Kadıköy", "acil": True}}
    k = _known(cons)
    assert [x["label"] for x in k] == ["Oda sayısı", "Semt"]  # bos cevap, tekrar ve bool atlanir
    assert k[0]["shared"] is True and k[0]["source"] == "answer"
    assert k[1]["shared"] is False and k[1]["source"] == "understood"  # modelin anladigi karsi tarafa gitmez


def test_known_hides_duplicates_of_answers_and_title():
    cons = {"first_message": "Arabamı satmak",
            "answers": [{"label": "Model yılı", "value": "2007 yıl", "shared": True},
                        {"label": "Kilometre", "value": "220000 km", "shared": True}],
            "matrix": {"object": "araba", "action": "satmak", "need": "alıcı bulmak"},
            "facts": {"km": 220000, "yil": 2007, "renk": "beyaz"}}
    assert [x["label"] for x in _known(cons)] == ["Model yılı", "Kilometre", "İhtiyaç", "Renk"]


def test_title_is_users_own_sentence():
    from app.agent.jobs import job_title
    assert job_title({"first_message": "arabamı satmak istiyorum"}, "Kullanıcı arabasını satmak istiyor") == "Arabamı satmak istiyorum"
    assert job_title({"first_message": "ikinci el buzdolabı"}, "x") == "İkinci el buzdolabı"
    assert job_title({}, "Ev boyası") == "Ev boyası"
    assert len(job_title({"first_message": "kelime " * 30}, "")) <= 60


def test_greeting_prefilter():
    from app.agent.intents import is_greeting
    for t in ["merhaba", "Selam!", "MERHABA", "iyi günler hocam", "selamün aleyküm", "Günaydın, nasılsın?"]:
        assert is_greeting(t), t
    for t in ["merhaba, musluğum damlatıyor", "selam araba satmak istiyorum", "boya", ""]:
        assert not is_greeting(t), t


def test_selling_leads_with_listing():
    st = lambda xs: [x["status"] for x in xs]  # noqa: E731
    assert st(plan_steps("pick_providers", 0, 0, "sell_asset")) == ["done", "done", "done", "now", "next", "next"]
    free = plan_steps("pick_providers", 0, 0, "sell_asset", free=True)   # fiyat acik degil: adim gorunur, beklemez
    assert st(free) == ["done", "done", "done", "done", "now", "next"] and "ücretsiz" in free[3]["label"]
    assert st(plan_steps("pick_providers", 0, 0, "sell_asset", listed=True)) == ["done"] * 5 + ["now"]
    # Yalniz tanidiklara gonderildiyse ilan yok, ucret adimi da yok
    assert st(plan_steps("awaiting_quotes", 1, 0, "sell_asset")) == ["done", "done", "done", "done", "now"]
    assert plan_steps("pick_providers", 0, 0, "sell_asset", listed=True, interests=2)[-1]["label"].startswith("2 ilgi")
    assert status_line("pick_providers", 0, 0, route="sell_asset") == "Hazır. İlanını yayınlaman yeterli."
    assert status_line("pick_providers", 0, 0, route="sell_asset", listed=True).startswith("İlanın yayında")
    assert status_line("pick_providers", 0, 0, route="get_service").startswith("Özet hazır")


def test_published_request_is_visible_progress():
    """Talep yayinlaninca (rehberden kimse secilmese de) adim tamamlanir ve durum bunu soyler."""
    assert _st(plan_steps("pick_providers", 0, 0, "get_service", listed=True)) == ["done", "done", "done", "done", "now"]
    assert "yayınla" in plan_steps("pick_providers", 0, 0, "get_service")[3]["label"]
    assert status_line("pick_providers", 0, 0, route="get_service", listed=True).startswith("Talebin yayında")
    assert status_line("pick_providers", 0, 0, route="get_service", listed=True, interests=2) == "2 kişi talebinle ilgilendi."
    assert "yayınla" in status_line("pick_providers", 0, 0, route="get_service")
