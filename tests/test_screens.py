"""Ekran zarfi: sayfayi sunucu kurar (blok katalogu, sira, vurgu); katalog disi blok girmez."""
import pytest
from pydantic import ValidationError

from app.screens.blocks import Screen
from app.screens.compose import _valid, listing_screen

BIZ = {
    "listing_id": "00000000-0000-0000-0000-0000000000b1", "title": "Selin Kuaför", "side": "supply",
    "kind": "offer_booking", "fields": [], "until": "2030-01-01T00:00:00+00:00", "age_days": 2, "own_intent_id": None,
    "business": {"offerings": [{"name": "Saç kesimi", "minutes": 30, "price_try": 400}],
                 "capabilities": ["quote", "rental", "booking"], "days_text": "Pazartesi - Cumartesi",
                 "open": "09:00", "close": "19:00", "break": None, "type_label": "Kuaför",
                 "place": {"city": "Samsun", "district": "İlkadım"}, "intro": None,
                 "listings": [{"listing_id": "00000000-0000-0000-0000-0000000000c1", "title": "Fön makinesi", "side": "supply"}]},
    "booking": {"services": [{"name": "Saç kesimi", "minutes": 30}]},
    "rental": {"items": [{"name": "Gelinlik", "price_try": 2000}], "max_days": 30, "horizon_days": 60},
    "reviews": {"avg": 4.5, "count": 2, "items": []},
}


def _types(blocks):
    return [b["type"] for b in blocks]


def test_business_screen_order_and_emphasis():
    s = listing_screen(BIZ)
    Screen.model_validate(s)
    assert _types(s["head"]) == ["header", "rating", "offerings", "facts", "notice"]
    # sahibinin sirasi korunur, mesaj sona; ilk yapilabilecek one cikar
    assert _types(s["blocks"]) == ["rental", "booking", "message", "reviews", "links", "action"]
    assert s["blocks"][0]["emphasis"] == "primary"
    assert s["blocks"][1]["emphasis"] == "normal"
    assert s["head"][0]["subtitle"] == "Kuaför · İlkadım"


def test_closed_or_missing_parts_do_not_show():
    x = {**BIZ, "reviews": None, "rental": None,
         "business": {**BIZ["business"], "capabilities": ["booking"], "listings": [], "open": None}}
    s = listing_screen(x)
    assert _types(s["blocks"]) == ["booking", "action"]
    assert [r["k"] for r in s["head"][-2]["rows"]] == ["Çalışma günleri", "Konum"]


def test_own_page_has_no_actions():
    s = listing_screen(BIZ, own=True)
    assert "booking" not in _types(s["blocks"]) and "message" not in _types(s["blocks"])


def test_single_listing_screen():
    x = {"listing_id": "x", "title": "Kombi tamiri", "side": "demand", "fields": [{"label": "İlçe", "value": "Atakum"}],
         "until": None, "age_days": 0, "role_label": "Kişisel", "own_intent_id": None}
    s = listing_screen(x)
    assert _types(s["head"]) == ["header", "facts"]
    assert s["blocks"][0] == {**s["blocks"][0], "type": "message", "button": "İlgileniyorum", "emphasis": "primary"}


def test_unknown_or_bad_blocks_are_dropped():
    kept = _valid([{"type": "script", "id": "x"}, {"type": "text", "id": "t", "text": "ok", "onclick": "x"},
                   {"type": "action", "id": "a", "label": "Dış", "href": "https://evil.example"},
                   {"type": "text", "id": "t2", "text": "kalır"}])
    assert [b.id for b in kept] == ["t2"]
    with pytest.raises(ValidationError):   # ayni kimlik iki kez
        Screen.model_validate({"screen": "x", "blocks": [{"type": "text", "id": "a", "text": "1"},
                                                         {"type": "text", "id": "a", "text": "2"}]})


def _panel(**kw):
    base = {"level": "Doğrulanmış", "verified": True, "roles": [], "jobs": {"open": 0}, "recent": [], "memories": [],
            "guest_save": None, "interests": [], "bookings": [], "orders": [], "booking_requests": 0,
            "order_requests": 0, "usage": {"used": 1, "limit": 50}}
    return {**base, **kw}


def test_panel_shows_only_what_exists():
    from app.screens.compose import panel_screen

    s = panel_screen(_panel())
    assert _types(s["blocks"]) == ["header", "memories", "usage"]
    s = panel_screen(_panel(verified=False, level="Misafir", guest_save={"days": 7, "available": True}))
    assert _types(s["blocks"])[:2] == ["header", "guest_save"]


def test_panel_puts_waiting_first_and_orders_by_role():
    from app.screens.compose import panel_screen

    roles = [{"key": "isletme", "label": "İşletme", "active": True, "page": {"intent_id": "x", "live": True}}]
    s = panel_screen(_panel(roles=roles, booking_requests=2, jobs={"open": 1, "need_you": 1}, recent=[{"intent_id": "i", "title": "t", "status": "s"}],
                            bookings=[{"id": "b"}]))
    t = _types(s["blocks"])
    assert t[:4] == ["header", "alert", "alert", "roles"] and s["screen"] == "panel.business"
    assert s["blocks"][1]["ask"] == "Bekleyen randevularım"
    s = panel_screen(_panel(roles=[{**roles[0], "active": False}], jobs={"open": 1}, recent=[{"intent_id": "i", "title": "t", "status": "s"}]))
    assert _types(s["blocks"])[1:3] == ["jobs_summary", "roles"] and s["screen"] == "panel.personal"


def test_starters_follow_open_modules():
    from app.screens.compose import DEFAULT_STARTERS, starters

    assert starters(set()) == list(DEFAULT_STARTERS)
    own = starters({"order", "quote"})
    assert own[0] == "Sayfam nasıl gidiyor?" and "Siparişler geldi mi?" in own and "Bekleyen randevularım" not in own
