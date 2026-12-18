"""Dogrulanmis yorumlar (app/agent/reviews.py, 013_reviews.sql)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.agent.flow import FlowError
from app.agent.reviews import clean_note, mark_reviewable


def test_only_finished_work_can_be_reviewed_once():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    iso = lambda d: (now + d).isoformat()
    bookings = [
        {"id": "b1", "status": "confirmed", "starts_at": iso(timedelta(hours=-3)), "minutes": 60},   # bitti
        {"id": "b2", "status": "confirmed", "starts_at": iso(timedelta(minutes=-30)), "minutes": 60},  # suruyor
        {"id": "b3", "status": "pending", "starts_at": iso(timedelta(days=-1)), "minutes": 30},
        {"id": "b4", "status": "confirmed", "starts_at": iso(timedelta(days=-40)), "minutes": 30},   # 30 gun gecti
        {"id": "b5", "status": "confirmed", "starts_at": iso(timedelta(days=-2)), "minutes": 30},    # zaten yorumlu
    ]
    orders = [{"id": "o1", "status": "fulfilled"}, {"id": "o2", "status": "accepted"}]
    mark_reviewable(bookings, orders, {"b5"}, now)
    assert [b["can_review"] for b in bookings] == [True, False, False, False, False]
    assert [o["can_review"] for o in orders] == [True, False]


def test_review_note_is_cleaned():
    assert clean_note("  çok   iyi  ") == "çok iyi"
    assert clean_note("") is None and clean_note(None) is None
    assert "[telefon]" in clean_note("beni 0532 111 22 33 arayın")
    assert len(clean_note("a" * 500)) == 200
    with pytest.raises(FlowError):
        clean_note("bakın www.ornek.com")
