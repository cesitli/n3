"""Meslek kisitlari (107, meslek kanunlari): kisit turun kaydindan okunur, ustten miras alir; kodda meslek adi yoktur."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import catalog, directory, limits
from app.agent.booking import Setup
from app.agent.flow import FlowError
from app.places.trades import by_key, trade_for

ALL = {"quote", "price", "sponsor", "review", "fee"}
PLACE = {"city": "Samsun", "district": "İlkadım"}


def _setup(t: str, **k) -> Setup:
    return Setup(**{"business_name": "Örnek Büro", "business_type": t, "place": PLACE, "days": [1, 2, 3, 4, 5], "open": "09:00", "close": "18:00",
                    "services": [{"name": "Danışma", "minutes": 30, "price_try": 500}], **k})


def test_limits_come_from_the_type_record_and_its_parents():
    t = by_key("avukat")
    assert not t.closed and catalog.closed_in("avukat") == ALL          # kendi kaydinda degil, ustunde
    assert catalog.license_for("avukat")["label"] and catalog.closed_why("avukat")
    assert catalog.closed_in("dis_klinigi") == ALL and not catalog.license_for("dis_klinigi")
    assert not catalog.closed_in("kuafor") and not catalog.closed_in(None) and limits.of_type("kuafor") is None


def test_general_health_fields_are_open_where_the_doctor_is_not():
    """Diyetisyen soran kisiye ozel teklif verir, sayfasinda fiyat yazamaz; hekim ikisini de yapamaz. `open` yazmayan yeni tur kapalidir."""
    ozgur = [t for t in catalog.current().trades if t.opened]
    assert {"diyetisyen", "psikolog", "fizyoterapist"} <= {t.key for t in ozgur}
    for t in ozgur:
        assert catalog.closed_in(t.key) == ALL - {"quote"} and "özel teklif" in catalog.closed_why(t.key), t.key
        assert limits.no_quotes({"kind": "get_service", "goal_summary": t.label, "constraints": {"type": t.key, "route": "get_service"}}) is None
        assert limits.quoteless(f"{t.label} arıyorum") is None
    assert catalog.closed_in("klinik") == ALL
    catalog._extra["deneme_hekim"] = catalog.make_type("deneme_hekim", {"label": "Deneme", "parents": ["saglik"]})
    catalog._extra["deneme_alt"] = catalog.make_type("deneme_alt", {"label": "Alt", "parents": ["diyetisyen"]})
    try:
        assert catalog.closed_in("deneme_hekim") == ALL and catalog.closed_in("deneme_alt") == ALL - {"quote"}
    finally:
        catalog._extra.pop("deneme_hekim"), catalog._extra.pop("deneme_alt")
    for text, key in (("diyetisyen arıyorum", "diyetisyen"), ("oğlum için konuşma terapisti", "konusma_terapisti"), ("evde hemşire lazım", "evde_hemsire"),
                      ("anneme bakıcı arıyorum", "bakici"), ("veteriner arıyorum", "veteriner")):
        assert trade_for(text, "get_service").key == key, text
    assert not catalog.closed_in("veteriner") and not catalog.closed_in("bakici")


def test_an_animals_health_is_not_a_persons():
    from app.agent.split import sensitive_category

    for text in ("kedimin hastalığı için veteriner lazım", "köpeğimin tedavisi ne kadar sürer", "bizim ineklerde hastalık var", "hayvan hastanesi arıyorum"):
        assert sensitive_category(text) is None, text
    for text in ("köpek ısırdı, tedavi olacağım", "kedim yüzünden hastalandım", "kedim ve annemin ilacı", "Kuşadası'nda tedavi merkezi", "tedavim için köpeğimi bırakacağım"):
        assert sensitive_category(text) == "health", text


def test_no_profession_names_in_the_code():
    root = Path(__file__).resolve().parents[1]
    keys = [t.key for t in catalog.current().trades if catalog.closed_in(t.key)]
    assert len(keys) > 3
    rx = re.compile(r"""["'](?:%s)["']""" % "|".join(keys))
    assert not [p.name for p in (root / "app").rglob("*.py") if rx.search(p.read_text(encoding="utf-8"))]
    assert not [p.name for p in (root / "app/web/static").glob("*.js") if rx.search(p.read_text(encoding="utf-8"))]


def test_who_is_limited():
    for text, key in (("Boşanma davası için avukat arıyorum", "avukat"), ("Diş hekimi arıyorum", "dis_klinigi"),
                      ("psikoloğumdan randevu alacağım", "psikolog"), ("saçımı kestireceğim", "kuafor")):
        assert trade_for(text, "get_service").key == key, text
    for text in ("dişli çark arıyorum", "disiplin kurulu", "diksiyon kursu arıyorum"):
        t = trade_for(text, "get_service")
        assert not (t and catalog.closed_in(t.key)), text


def test_a_limited_job_lists_pages_instead_of_collecting_quotes():
    job = {"kind": "get_service", "goal_summary": "avukat", "constraints": {"type": "avukat", "route": "get_service"}}
    no = limits.no_quotes(job)
    assert no and "Avukat" in no["text"] and "randevu" in no["text"]
    assert limits.no_quotes({**job, "constraints": {"type": "kuafor", "route": "get_service"}}) is None
    assert limits.no_quotes({**job, "kind": "offer_booking", "constraints": {"type": "avukat"}}) is None      # sayfa kurmak serbest
    assert limits.no_quotes({**job, "kind": "plan_event", "constraints": {"type": "avukat", "route": "plan_event"}}) is None


def test_prices_do_not_enter_the_page():
    s = _setup("avukat", license_no="İstanbul Barosu 1", rates=[{"days": [], "from": "18:00", "to": "20:00", "percent": 20}],
               extras=[{"name": "Dosya okuma", "price_try": 100}])
    s.limit()
    assert s.services[0].price_try is None and s.extras[0].price_try is None and not s.rates and s.license_no
    k = _setup("kuafor", license_no="Oda 12")
    k.limit()
    assert k.services[0].price_try == 500 and k.license_no is None      # sicil numarasi yalniz isteyen turde
    for bad in ("Danışma 500 TL", "%20 indirim", "İlk görüşme ücretsiz"):
        with pytest.raises(FlowError):
            _setup("avukat", intro=bad).limit()
    _setup("avukat", intro="20 yıldır aile hukuku alanında çalışıyoruz.").limit()


def test_leaving_the_type_blank_does_not_lift_the_limit():
    s = _setup("diger", business_name="Deneme Hukuk Bürosu")
    s.limit()
    assert s.business_type == "avukat" and s.services[0].price_try is None


def test_old_prices_are_hidden_when_a_limit_arrives_later():
    a = {"type": "avukat", "booking": {"services": [{"name": "Danışma", "price_try": 500, "minutes": 30}]}, "offerings": [{"name": "Danışma", "price_try": 500}]}
    out = limits.without_prices(a)
    assert "price_try" not in str(out) and out["booking"]["services"][0]["minutes"] == 30
    assert limits.without_prices({**a, "type": "kuafor"})["offerings"][0]["price_try"] == 500


def test_directory_keeps_only_the_appointment_sentence():
    from app import actions

    got = directory.sentences(by_key("avukat"))
    assert got and all(actions.hold(k) for k in got)


def test_search_and_titles_do_not_promise_prices():
    from datetime import datetime

    from app.agent import find
    from app.agent.booking import KIND

    row = {"id": "x", "owner_id": None, "created_at": datetime.now(), "name": "Örnek Büro", "attributes": {
        "kind": KIND, "type": "avukat", "place": PLACE, "offerings": [{"name": "Danışma", "price_try": 500, "minutes": 30}],
        "booking": {"services": [{"name": "Danışma", "price_try": 500, "minutes": 30}]}, "capabilities": ["booking"]}}
    assert all(r.price is None and not r.price_text for r in find.records(row))
    for t in catalog.current().trades:
        if catalog.closed_in(t.key):
            assert "iyat" not in directory.country_title(t) and "eklif" not in directory.country_title(t), t.key
