"""Vekilin teklif onerisi: acik cekirdek kurali (model yok, ucretli one cikarma yok)."""
from app.cards.core_cards import recommend_quote


def _q(i, price, when, verified=False, at="2026-12-19T10:00:0%d"):
    labels = {"today": "Bugün", "this_week": "Bu hafta", "next_week": "Gelecek hafta", "later": "Daha sonra"}
    return {"id": f"q{i}", "provider": f"Usta {i}", "price": price, "when": labels.get(when, "-"),
            "when_key": when, "verified": verified, "received_at": at % i}


def test_empty_has_no_recommendation():
    assert recommend_quote([], urgent=False) == ([], None, None)


def test_cheapest_first_when_not_urgent():
    ranked, rec, why = recommend_quote([_q(1, 1500, "today"), _q(2, 1250, "next_week")], urgent=False)
    assert rec == "q2" and [q["id"] for q in ranked] == ["q2", "q1"]
    assert why.startswith("En uygun tutar (1.250 TL)") and "Sıradaki: Usta 1, 1.500 TL, bugün" in why


def test_earliest_first_when_urgent():
    ranked, rec, why = recommend_quote([_q(1, 1250, "next_week"), _q(2, 1500, "today")], urgent=True)
    assert rec == "q2" and why.startswith("İşin acil olduğu için")
    assert "En erken başlayan (bugün)" in why


def test_missing_price_goes_last():
    _, rec, _ = recommend_quote([_q(1, None, "today"), _q(2, 2000, "later")], urgent=False)
    assert rec == "q2"


def test_tie_prefers_verified_then_earlier_arrival():
    _, rec, why = recommend_quote([_q(1, 1000, "today"), _q(2, 1000, "today", verified=True)], urgent=False)
    assert rec == "q2" and "doğrulanmış" in why
    _, rec, why = recommend_quote([_q(1, 1000, "today"), _q(2, 1000, "today")], urgent=False)
    assert rec == "q1" and "ilk gelen" in why


def test_same_price_earlier_start_wins():
    _, rec, why = recommend_quote([_q(1, 900, "later"), _q(2, 900, "this_week")], urgent=False)
    assert rec == "q2" and "daha erken" in why


def test_reason_never_exceeds_schema_limit():
    long = [dict(_q(i, 1000 + i, "today"), provider="Çok Uzun İsimli Tesisat ve Isıtma Hizmetleri " * 3) for i in (1, 2)]
    _, _, why = recommend_quote(long, urgent=True)
    assert len(why) <= 200
