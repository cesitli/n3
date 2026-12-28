"""Anonim ogrenme ornegi (034): kimlik ve iletisim bilgisi metinden cikar, ozel nitelikli is girmez."""
from app.privacy.anonymize import MAX_LINES, job_sample, loose_sample, name_tokens, samples, scrub


def test_scrub_removes_identity():
    t = scrub("Adım Ahmet Yılmaz, numaram 0532 111 22 33, mail ali@ornek.com. Çiçek Mahallesi Gül Sk. No: 12 "
              "Daire 5. 12.03.2026'da gelin, abone no 4567891. Plakam 34 ABC 123, site www.ornek.com")
    for bad in ("Ahmet", "Yılmaz", "0532", "ali@", "Çiçek", "Gül", "No: 12", "Daire 5", "12.03.2026", "4567891",
                "34 ABC", "ornek.com"):
        assert bad not in t, (bad, t)
    assert "[ad]" in t and "[telefon]" in t and "[adres]" in t


def test_scrub_titles_and_known_names():
    t = scrub("Mehmet Usta dün geldi, Ayşe Hanım da aradı. Kemal kombiyi baktı.", name_tokens(["Kemal Demir"]))
    assert "Mehmet" not in t and "Ayşe" not in t and "Kemal" not in t
    assert "Usta" in t and "kombiyi" in t   # konu kalir


def test_scrub_keeps_topic_and_prices():
    t = scrub("Kombim arızalı, 1500 TL'ye kadar öderim, yarın akşam gelsin")
    assert t == "Kombim arızalı, 1500 TL'ye kadar öderim, yarın akşam gelsin"


def _intent(**c):
    return {"id": "x", "kind": "get_service", "state": "closed", "result": {"outcome": "gave_up", "quote": {"provider": "Veli"}},
            "constraints": {"first_message": "Kombim arızalı", "route": "get_service", "round": 1, **c}}


def test_job_sample_structure_without_ids():
    events = [{"kind": "chat_message", "payload": {"text": "Kombim arızalı, numaram 0532 111 22 33"}},
              {"kind": "chat_reply", "payload": {"text": "Hemen bakalım."}},
              {"kind": "card_rendered", "payload": {"provider": "Veli Usta"}}]
    answers = [{"id": "urgency", "type": "single_select", "label": "Ne zaman?", "raw": "today", "value": "Bugün"},
               {"id": "area", "type": "location", "raw": {"area_id": "samsun-atakum", "district": "Atakum", "radius": 5}},
               {"id": "note", "type": "text", "free_text": True, "value": "Selim Bey'in evi, 3. kat"}]
    s = job_sample(_intent(answers=answers), events, name_tokens(["Veli Usta"]))
    assert s["kind"] == "get_service" and s["outcome"] == "gave_up" and s["state"] == "closed"
    assert s["dialog"][0] == {"r": "u", "t": "Kombim arızalı, numaram [telefon]"}
    assert {"id": "area", "type": "location", "il": "samsun"} in s["answers"]
    assert {"id": "urgency", "type": "single_select", "label": "Ne zaman?", "value": "today"} in s["answers"]
    txt = str(s)
    for bad in ("Atakum", "Selim", "Veli", "quote", "'id': 'x'", "0532"):
        assert bad not in txt, bad


def test_sensitive_jobs_and_lines_are_dropped():
    assert job_sample(_intent(sensitive_flag=True), [], set()) is None
    assert job_sample(_intent(consent_model="deepseek"), [], set()) is None
    assert job_sample({**_intent(), "kind": "offer_booking"}, [], set()) is None
    assert job_sample(_intent(), [{"kind": "consent_given", "payload": {}}], set()) is None
    s = loose_sample([{"kind": "chat_message", "payload": {"text": "Kanser tedavisi görüyorum"}},
                      {"kind": "chat_message", "payload": {"text": "Merhaba"}}], set())
    assert s == {"v": 1, "scope": "chat", "dialog": [{"r": "u", "t": "Merhaba"}]}
    assert loose_sample([{"kind": "chat_message", "payload": {"text": "sağlık raporum"}}], set()) is None


def test_uzun_sohbetin_hicbir_satiri_atilmaz():
    ev = [{"kind": "chat_message", "payload": {"text": f"soru {i}"}} for i in range(2 * MAX_LINES + 5)]
    for intent in (None, {"kind": "offer", "state": "closed", "constraints": {}, "result": {}}):
        got = samples(intent, ev, set())
        assert [d["t"] for s in got for d in s["dialog"]] == [f"soru {i}" for i in range(len(ev))]
        assert all(len(s["dialog"]) <= MAX_LINES for s in got)
    assert samples({"kind": "offer", "state": "closed", "constraints": {"sensitive_flag": True}, "result": {}}, ev, set()) == []
