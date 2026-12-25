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
    assert _types(s["head"]) == ["header", "rating", "calls", "offerings", "facts", "notice"]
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


def test_own_page_looks_like_the_customers_and_leads_to_the_job():
    job = "00000000-0000-0000-0000-0000000000d1"
    s, seen = listing_screen({**BIZ, "own_intent_id": job}, own=True), listing_screen(BIZ)
    assert s["head"][0]["items"][0]["href"] == "/is/" + job
    assert s["head"][1:] == seen["head"] and s["blocks"] == seen["blocks"]


def test_page_calls_come_from_the_open_modules():
    """Dugmeler sahibinin actigi islemlerden gelir: her kalem onu isteyebilecegi ilk module, hicbiri yoksa mesaja gider."""
    biz = {**BIZ["business"], "capabilities": ["quote", "order", "booking"], "contact": {"phone": "+903621234567"},
           "offerings": [{"name": "Saç kesimi", "minutes": 30}, {"name": "Bal", "price_try": 200}, {"name": "Danışma"}]}
    s = listing_screen({**BIZ, "business": biz, "order": {"items": [{"name": "Bal · 1 kg"}], "delivery": []}})
    calls = next(b for b in s["head"] if b["type"] == "calls")["items"]
    assert calls == [{"label": "Sipariş ver", "to": "order"}, {"label": "Randevu al", "to": "booking"},
                     {"label": "Mesaj bırak", "to": "message"}, {"label": "Ara", "tel": "+903621234567"}]
    offers = next(b for b in s["head"] if b["type"] == "offerings")["items"]
    assert [o["call"]["to"] for o in offers] == ["booking", "order", "message"] and offers[2]["call"]["label"] == "Bilgi iste"
    shut = listing_screen({**BIZ, "ended": True, "booking": None, "rental": None, "business": {**biz, "capabilities": [], "contact": None}})
    assert "calls" not in _types(shut["head"]) and "call" not in str(shut["head"])


def test_single_listing_screen():
    x = {"listing_id": "x", "title": "Kombi tamiri", "side": "demand", "fields": [{"label": "İlçe", "value": "Atakum"}],
         "until": None, "age_days": 0, "role_label": "Kişisel", "own_intent_id": None}
    s = listing_screen(x)
    assert _types(s["head"]) == ["header", "facts"]
    assert s["blocks"][0] == {**s["blocks"][0], "type": "message", "button": "İlgileniyorum", "emphasis": "primary"}


def test_owner_sees_the_same_listing_with_a_way_back():
    x = {"listing_id": "x", "title": "Kombi tamiri", "side": "demand", "fields": [{"label": "İlçe", "value": "Atakum"}],
         "until": None, "age_days": 0, "role_label": "Kişisel", "own_intent_id": None}
    job = "0b8f7a52-3c1d-4e6f-8a9b-1c2d3e4f5a6b"
    own, seen = listing_screen({**x, "own_intent_id": job}, own=True), listing_screen(x)
    assert own["head"][0]["items"][0] == {**own["head"][0]["items"][0], "href": f"/is/{job}", "label": "Talebini yönet"}
    assert own["head"][1:] == seen["head"]                       # herkesin gordugu
    assert "message" not in _types(own["blocks"])                # kendine ilgi bildirmez
    assert listing_screen({**x, "side": "supply", "own_intent_id": job}, own=True)["head"][0]["items"][0]["label"] == "İlanını yönet"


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
    assert _types(s["blocks"])[:2] == ["header", "alert"] and "7 gün" in s["blocks"][1]["text"]
    assert next(t for t in s["tabs"] if t["id"] == "bilgilerim")["blocks"] == ["guest_save"]


def test_panel_puts_waiting_first_and_orders_by_role():
    from app.screens.compose import panel_screen

    roles = [{"key": "isletme", "label": "İşletme", "active": True, "page": {"intent_id": "x", "live": True}}]
    s = panel_screen(_panel(roles=roles, booking_requests=2, jobs={"open": 1, "need_you": 1}, recent=[{"intent_id": "i", "title": "t", "status": "s"}],
                            bookings=[{"id": "b"}]))
    t = _types(s["blocks"])
    assert t[:4] == ["header", "alert", "alert", "roles"] and s["screen"] == "panel.business"
    assert s["blocks"][1]["ask"] == "Bekleyen randevularım"
    s = panel_screen(_panel(roles=[{**roles[0], "active": False}], jobs={"open": 1}, recent=[{"intent_id": "i", "title": "t", "status": "s"}]))
    # Islerim ozeti Panelim'de tekrarlanmaz (isler ana ekranda ve sagdaki listede)
    assert _types(s["blocks"])[1] == "roles" and "jobs_summary" not in _types(s["blocks"])
    assert s["screen"] == "panel.personal"


def test_panel_tabs_and_business_tools_inside_business_role():
    from app.screens.compose import panel_screen

    roles = [{"key": "personal", "label": "Kişisel", "active": True, "page": None},
             {"key": "isletme", "label": "İşletme", "active": False, "page": {"intent_id": "x", "live": True}}]
    s = panel_screen(_panel(roles=roles, hrm={"team": 2, "pending": 0, "off_today": 1}, crm={"count": 3, "due": 0},
                            profile={"name": "A"}, account={"has_password": True}))
    assert [t["title"] for t in s["tabs"]] == ["Rollerim", "Hatırladıklarım & Sohbetlerim", "Kullanım", "Bilgilerim & Güvenlik"]
    tabs = {t["id"]: t["blocks"] for t in s["tabs"]}
    assert tabs["rollerim"] == ["roles"] and tabs["hatirladiklarim"] == ["memories"] and tabs["kullanim"] == ["usage"]
    assert tabs["bilgilerim"] == ["profile", "account"]
    ids = [b["id"] for b in s["blocks"]]
    assert "hrm" not in ids and "crm" not in ids   # ayri kart degil: isletme rolunun akordeonunda
    data = next(b for b in s["blocks"] if b["id"] == "roles")["data"]
    assert "tools" not in data[0]
    assert [t["title"] for t in data[1]["tools"]] == ["Müşteri defteri", "İzin ve çalışma planı"]
    # sekmede olmayan blok kimligi reddedilir
    from pydantic import ValidationError

    from app.screens.blocks import Screen
    with pytest.raises(ValidationError):
        Screen.model_validate({"screen": "x", "blocks": [{"type": "text", "id": "a", "text": "1"}],
                               "tabs": [{"id": "t", "title": "T", "blocks": ["b"]}]})


def test_starters_follow_open_modules():
    from app import actions
    from app.screens.compose import starters

    assert starters(set()) == actions.examples()
    own = starters({"order", "quote"})
    assert own[0] == "Sayfam nasıl gidiyor?" and "Siparişler geldi mi?" in own and "Bekleyen randevularım" not in own


def test_tools_of_lists_only_tools_with_data_and_counts_waiting():
    """Sol kenardaki Araclar panelle ayni kurala uyar: yalniz verisi olan arac; bekleyen varsa sayisi."""
    from app.screens.compose import tools_of

    t = tools_of({"stock": {"tracked": 3, "low": 1, "low_items": ["Bal · 1 kg", "Tarhana"]},
                  "hrm": {"team": 2, "pending": 1, "off_today": 0}, "crm": None})
    assert [(x["id"], x["href"], x["badge"]) for x in t] == [("hrm", "/izinler", 1), ("stock", "/stok", 2)]
    assert tools_of({}) == []
