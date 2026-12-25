"""Randevu sayfasi: niyet ayrimi, kurulum dogrulamasi, saat izgarasi, il/ilce/mahalle verisi (veritabani gerekmez)."""
from datetime import date, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.agent.booking import TZ, Setup, changes, draft_stock, grid, guess_type, is_offer_booking
from app.places import areas


@pytest.mark.parametrize("text,yes", [
    ("Kuaför salonum için randevu vereceğim", True),
    ("randevu vermek istiyorum", True),
    ("Müşterilerim online randevu alabilsin", True),
    ("tırnak salonumda randevu veriyorum", True),
    ("Kuaförden randevu almak istiyorum", False),
    ("berbere randevu alacağım", False),
    ("Bana yarın randevu verir misiniz", False),
    ("Saçımı kestireceğim", False),
])
def test_offer_vs_request(text, yes):
    assert is_offer_booking(text) is yes


def test_guess_type():
    assert guess_type("Berber dükkanım için randevu") == "berber"
    assert guess_type("Kuaför salonum") == "kuafor"
    assert guess_type("randevu vermek istiyorum") == "diger"


BASE = {"business_name": "Deneme", "business_type": "kuafor", "services": [{"name": "Saç kesimi", "minutes": 30}],
        "days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "19:00",
        "place": {"city": "Samsun", "district": "ilkadım"}}


def test_setup_validation():
    s = Setup.model_validate(BASE)
    assert s.place.district == "İlkadım"
    for bad in ({"close": "08:00"}, {"business_name": "Ara 0532 111 22 33"}, {"days": [8]},
                {"services": [{"name": "X kesim", "minutes": 33}]},
                {"services": [{"name": "Fön", "minutes": 30}, {"name": "fön", "minutes": 30}]},
                {"break": {"from": "20:00", "to": "21:00"}},
                {"place": {"city": "Samsun", "district": "Kadıköy"}}):
        with pytest.raises(ValidationError):
            Setup.model_validate({**BASE, **bad})


def test_grid_respects_break_capacity_and_notice():
    cfg = {"days": [1, 2, 3, 4, 5, 6, 7], "open": "09:00", "close": "12:00", "step": 30, "capacity": 1,
           "break": {"from": "10:00", "to": "10:30"}, "horizon_days": 14, "min_notice": 60}
    day = date.today() + timedelta(days=2)
    now = datetime.now(TZ)
    busy = [(datetime(day.year, day.month, day.day, 11, 0, tzinfo=TZ), datetime(day.year, day.month, day.day, 11, 30, tzinfo=TZ))]
    g = grid(cfg, day, 60, busy, now)
    assert [s["time"] for s in g] == ["09:00", "10:30", "11:00"]
    assert [s["free"] for s in g] == [True, False, False]
    assert grid({**cfg, "capacity": 2}, day, 60, busy, now)[1]["free"] is True
    assert grid({**cfg, "days": []}, day, 30, [], now) == []


def test_areas_data():
    assert len(areas.cities()) == 81
    assert "İlkadım" in areas.districts("Samsun")
    assert any(n["name"] == "Kale" for n in areas.neighborhoods("Samsun", "İlkadım"))
    assert areas.locate(41.2867, 36.33)["district"] == "İlkadım"
    assert areas.locate(48.1, 11.5) is None


def test_business_page_offerings_variants_and_capabilities():
    from app.agent.booking import public_business

    s = Setup.model_validate({**BASE, "capabilities": ["booking", "quote"], "services": [
        {"name": "Saç boyama", "minutes": 90, "price_try": 1500,
         "variants": [{"name": "Kısa saç"}, {"name": "Uzun saç", "minutes": 150, "price_try": 2200}]},
        {"name": "Saç bakım kremi", "unit": "adet", "price_try": 350}]})          # urun: suresiz, randevuya girmez
    assert s.bookable() == [{"name": "Saç boyama · Kısa saç", "minutes": 90, "price_try": 1500},
                            {"name": "Saç boyama · Uzun saç", "minutes": 150, "price_try": 2200}]
    assert s.booking_config()["services"] == s.bookable()
    assert s.config()["services"][1] == {"name": "Saç bakım kremi", "unit": "adet", "price_try": 350}

    quote_only = Setup.model_validate({**BASE, "capabilities": ["quote"], "services": [
        {"name": "Evden eve nakliye", "unit": "sefer", "price_try": 8000}, {"name": "Parça eşya", "unit": "adet"}]})
    assert quote_only.booking_config() is None and quote_only.bookable() == []
    with pytest.raises(ValidationError):   # randevu acik ama suresi olan hizmet yok
        Setup.model_validate({**BASE, "capabilities": ["booking"], "services": [{"name": "Nakliye", "unit": "sefer"}]})
    with pytest.raises(ValidationError):
        Setup.model_validate({**BASE, "services": [{"name": "Boya", "minutes": 30,
                                                    "variants": [{"name": "Uzun"}, {"name": "uzun"}]}]})
    with pytest.raises(ValidationError):
        Setup.model_validate({**BASE, "services": [{"name": "Boya", "minutes": 30, "unit": "100 TL"}]})

    attrs = {"kind": "offer_booking", "offerings": quote_only.offerings(), "capabilities": ["quote"],
             "hours": {"days": [1, 2, 3, 4, 5], "open": "09:00", "close": "18:00"}, "type_label": "Nakliyat"}
    b = public_business(attrs)
    assert b["capabilities"] == ["quote"] and b["offerings"][0]["unit"] == "sefer"
    assert b["days_text"] == "Pazartesi - Cuma"
    old = {"kind": "offer_booking", "booking": {"services": [{"name": "Fön", "minutes": 30}], "days": [1], "open": "09:00",
                                                "close": "18:00"}}
    assert public_business(old)["capabilities"] == ["booking"]                 # eski sayfa
    assert public_business({"kind": "listing_x"}) is None


def test_role_page_intro_and_ref():
    from app.agent.booking import public_business, role_ref

    s = Setup.model_validate({**BASE, "intro": "  Mahallenin   sorunlarını dinliyorum ", "capabilities": ["quote"],
                              "services": [{"name": "Altyapı"}, {"name": "Ulaşım"}]})
    assert s.intro == "Mahallenin sorunlarını dinliyorum" and s.config()["intro"] == s.intro
    with pytest.raises(ValidationError):
        Setup.model_validate({**BASE, "intro": "Ara: 0532 111 22 33"})
    assert role_ref("e1") == role_ref("e1") != role_ref("e2") and len(role_ref("e1")) == 16 and role_ref(None) is None
    b = public_business({"kind": "offer_booking", "intro": "Merhaba", "role_label": "Meclis üyesi", "capabilities": ["quote"],
                         "offerings": s.offerings(), "hours": {"days": [2, 4], "open": "10:00", "close": "12:00"}})
    assert b["intro"] == "Merhaba" and b["days_text"] == "Sal, Per"


def test_role_page_form_follows_role():
    """Rol sayfasi kuafor formu degildir: tur, konular, sozler ve yetenekler rolden gelir."""
    from app.agent.booking import (
        _listing_attrs,
        is_role_page,
        page_profile,
        page_types,
        role_draft,
        role_type_guess,
    )

    assert role_type_guess("Meclis üyeliği") == "meclis_uyesi"
    assert role_type_guess("Muhtarlık") == "muhtar"
    assert role_type_guess("Ebeveyn") == "diger"
    d = role_draft(None, "meclis_uyesi")
    assert d["capabilities"] == ["quote"] and d["services"] and d["services"][0]["name"] == "İmar ve ruhsat"
    types = page_types("meclis_uyesi", role=True)
    assert [t["key"] for t in types] == ["meclis_uyesi", "diger"]           # kuafor listesi yok
    assert [t["key"] for t in page_types("kuafor", role=False)] == ["kuafor", "diger"]
    assert page_types("diger", role=True) == []
    p = page_profile(True, "Meclis üyeliği", "meclis_uyesi")
    assert p["audience"] == "Vatandaşlar" and "Meclis üyeliği" in p["name_hint"] and "Kuaför" not in p["name_hint"]
    assert page_profile(True, "Ebeveyn", "diger")["audience"] == "Sayfana gelenler"
    assert page_profile(False, None, "kuafor")["audience"] == "Müşterilerin"
    assert is_role_page({"page": "role"}, "isletme")
    assert is_role_page({"first_message": "Meclis üyeliği sayfası"}, "meclis_uyeligi")
    assert not is_role_page({"first_message": "Kuaför salonum için randevu vereceğim"}, "isletme")
    # yalniz mesaj/istek acik sayfada calisma saatleri yayinlanmaz
    s = Setup.model_validate({**BASE, "business_type": "meclis_uyesi", "capabilities": ["quote"],
                              "services": [{"name": "İmar ve ruhsat"}]})
    r = {"role_name": "meclis_uyeligi", "role_label": "Meclis üyeliği", "role_edge_id": "e1", "role_sensitive": True}
    a = _listing_attrs(s, r, None)
    assert "hours" not in a and not any(f["label"] == "Saatler" for f in a["fields"]) and a["unlisted"]


def test_team_resources_validate_and_slots():
    """Ekip/kaynak: anahtar sabit, yalniz listedeki hizmetler, kisi bazli bos saat (core.request_booking ile ayni)."""
    from datetime import datetime, timedelta

    from app.agent.booking import TZ, can_do, grid

    svc = [{"name": "Saç kesimi", "minutes": 30}, {"name": "Saç boyama", "minutes": 60, "variants": [{"name": "Uzun"}]}]
    s = Setup.model_validate({**BASE, "capabilities": ["booking"], "services": svc, "resources": [
        {"name": "Ayşe", "title": "Usta", "skills": ["Saç kesimi", "Saç boyama"]},
        {"name": "Mehmet", "skills": ["Saç kesimi"], "days": [2, 3], "open": "12:00", "close": "18:00"}]})
    assert [r.key for r in s.resources] == ["ayse", "mehmet"]
    cfg = s.booking_config()
    assert cfg["capacity"] == 2 and cfg["resources"][1]["days"] == [2, 3] and "skills" in cfg["resources"][0]
    assert can_do(["Saç boyama"], ["Saç boyama · Uzun"]) and not can_do(["Saç kesimi"], ["Saç boyama · Uzun"])
    with pytest.raises(ValidationError):   # listede olmayan hizmet
        Setup.model_validate({**BASE, "services": svc, "resources": [{"name": "Ali", "skills": ["Manikür"]}]})
    with pytest.raises(ValidationError):   # telefon numarasi ad olarak yazilamaz
        Setup.model_validate({**BASE, "services": svc, "resources": [{"name": "0532 111 22 33"}]})
    with pytest.raises(ValidationError):   # ayni ad iki kez
        Setup.model_validate({**BASE, "services": svc, "resources": [{"name": "Ali"}, {"name": "ali"}]})

    now = datetime.now(TZ)
    d = now.date() + timedelta(days=1)
    while d.isoweekday() not in (2, 3):
        d += timedelta(days=1)
    cfg = {**cfg, "days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "19:00", "min_notice": 0, "horizon_days": 30}
    noon = datetime.combine(d, datetime.min.time(), TZ).replace(hour=12)
    busy = [(noon, noon + timedelta(minutes=30), "ayse")]
    g = {x["time"]: x["free"] for x in grid(cfg, d, 30, busy, now, names=["Saç kesimi"])}
    assert g["09:00"] and g["12:00"]           # 12:00'de Ayse dolu ama Mehmet bos
    g = {x["time"]: x["free"] for x in grid(cfg, d, 30, busy, now, names=["Saç kesimi"], resource="ayse")}
    assert not g["12:00"]
    g = {x["time"] for x in grid(cfg, d, 30, busy, now, names=["Saç kesimi"], resource="mehmet")}
    assert "09:00" not in g and "12:00" in g   # Mehmet'in kendi saatleri
    g = {x["time"]: x["free"] for x in grid(cfg, d, 60, busy, now, names=["Saç boyama · Uzun"])}
    assert not g["12:00"]                       # boyamayi yalniz Ayse yapar


def test_order_items_delivery_and_stock_overlay():
    """Siparis: kalemler (secenek ayri kalem, stok secenekte), teslim sekli varsayilani, guncel stok formda."""
    from app.agent.orders import overlay_stock

    svc = [{"name": "Bal", "unit": "adet", "price_try": 450, "stock": 12},
           {"name": "Tişört", "price_try": 300, "variants": [{"name": "M", "stock": 3}, {"name": "L", "price_try": 320}]},
           {"name": "Saç kesimi", "minutes": 30}]
    s = Setup.model_validate({**BASE, "capabilities": ["order", "quote"], "services": svc})
    assert [d.kind for d in s.delivery] == ["pickup"]              # teslim secilmezse gelip alma
    oc = s.order_config()
    assert oc["items"][0] == {"name": "Bal", "unit": "adet", "price_try": 450, "stock": 12}
    assert oc["items"][1] == {"name": "Tişört · M", "price_try": 300, "stock": 3}
    assert oc["items"][2] == {"name": "Tişört · L", "price_try": 320}   # stok yok = sinirsiz
    assert s.booking_config() is None and s.config()["delivery"] == [{"kind": "pickup"}]
    s2 = Setup.model_validate({**BASE, "capabilities": ["order"], "services": svc,
                               "delivery": [{"kind": "cargo", "fee_try": 90}, {"kind": "pickup"}]})
    assert s2.order_config()["delivery"] == [{"kind": "cargo", "fee_try": 90}, {"kind": "pickup"}]
    with pytest.raises(ValidationError):
        Setup.model_validate({**BASE, "capabilities": ["order"], "services": svc,
                              "delivery": [{"kind": "cargo"}, {"kind": "cargo"}]})
    with pytest.raises(ValidationError):
        Setup.model_validate({**BASE, "capabilities": ["order"], "services": [{"name": "Bal", "stock": -1}]})
    # yayindaki sayfada onaylanan siparisler stoktan dustu: form guncel sayiyi gosterir
    live = {"order": {"items": [{"name": "Bal", "stock": 9}, {"name": "Tişört · M", "stock": 1}]}}
    form = overlay_stock(s.config(), live)
    assert form["services"][0]["stock"] == 9 and form["services"][1]["variants"][0]["stock"] == 1
    assert overlay_stock(s.config(), None) == s.config()


def test_book_in_takes_resource():
    """Ekipten secilen kisi randevu isteginde gelir (alan yanlis modele konmustu)."""
    from app.api.routes import BookIn, InterestIn

    b = BookIn.model_validate({"services": ["Saç kesimi"], "day": "2030-01-02", "time": "10:00", "name": "Ali Can",
                               "phone": "05321112233", "consent": True, "resource": "ayse"})
    assert b.resource == "ayse"
    assert "resource" not in InterestIn.model_fields


def test_changes_lists_what_the_customer_will_see_differently():
    old = {"business_name": "A", "capabilities": ["booking"], "days": [1, 2], "open": "09:00", "close": "18:00",
           "services": [{"name": "Kesim", "minutes": 30, "price_try": 400}, {"name": "Krem", "price_try": 100, "stock": 5}],
           "place": {"city": "Samsun", "district": "Atakum"}}
    new = {**old, "capabilities": ["booking", "order"], "days": [1, 2, 3],
           "services": [{"name": "Kesim", "minutes": 45, "price_try": 400}, {"name": "Fön", "minutes": 30}]}
    ch = changes(old, new)
    assert {"op": "~", "label": "Kesim", "detail": "30 dk → 45 dk"} in ch
    assert {"op": "+", "label": "Fön", "detail": "30 dk"} in ch
    assert {"op": "-", "label": "Krem", "detail": "sayfadan kalkacak"} in ch
    assert any(c["label"] == "Ne sunuyorsun" and c["op"] == "+" for c in ch)
    assert any(c["label"] == "Çalışma saatleri" for c in ch)
    assert changes(old, dict(old)) == []


def test_draft_keeps_owner_stock_but_follows_orders_elsewhere():
    base = {"services": [{"name": "Krem", "stock": 5}, {"name": "Şampuan", "stock": 9}]}
    edit = {"services": [{"name": "Krem", "stock": 20}, {"name": "Şampuan", "stock": 9}]}
    live = {"order": {"items": [{"name": "Krem", "stock": 4}, {"name": "Şampuan", "stock": 7}]}}
    out = {s["name"]: s["stock"] for s in draft_stock(edit, base, live)["services"]}
    assert out == {"Krem": 20, "Şampuan": 7}   # elle yazilan korunur, dokunulmayan siparislerle dusen stok
