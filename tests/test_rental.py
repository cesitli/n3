"""Kiralama: gun araligiyla rezervasyon (014). Kurallar core.request_rental ile ayni."""
from datetime import date, datetime, time, timedelta

import pytest
from pydantic import ValidationError

from app.agent.booking import (
    TZ,
    Setup,
    defaults,
    offer_draft,
    public_rental,
    rental_first_day,
    rental_free,
)
from app.api.routes import RentIn
from tests.test_booking import BASE


def test_rental_setup_and_config():
    s = Setup.model_validate({**BASE, "capabilities": ["rental", "quote"], "services": [
        {"name": "Karavan", "unit": "gün", "price_try": 3000, "rent_units": 2},
        {"name": "Kamp sandalyesi", "unit": "adet"}]})
    assert s.rental_config()["items"] == [{"name": "Karavan", "units": 2, "price_try": 3000}]
    assert s.booking_config() is None
    with pytest.raises(ValidationError):   # kiralama acik ama kiralik adedi yazilmamis
        Setup.model_validate({**BASE, "capabilities": ["rental"], "services": [{"name": "Karavan"}]})
    with pytest.raises(ValidationError):
        Setup.model_validate({**BASE, "capabilities": ["rental"], "services": [{"name": "Karavan", "rent_units": 99}]})
    attrs = {"capabilities": ["rental"], "rental": s.rental_config()}
    pub = public_rental(attrs)
    assert pub["items"] == [{"name": "Karavan", "price_try": 3000}]   # adet gorunmez
    assert public_rental({"rental": s.rental_config(), "capabilities": ["quote"]}) is None


def test_rental_free_counts_each_day():
    cfg = {"items": [{"name": "Karavan", "units": 2}]}
    d0 = date(2030, 5, 1)
    at = lambda d: datetime.combine(d, time(0), TZ)
    busy = [(at(d0), at(d0 + timedelta(days=3)), "Karavan"),          # 1-3 Mayis
            (at(d0 + timedelta(days=2)), at(d0 + timedelta(days=4)), "Karavan"),   # 3-4 Mayis
            (at(d0), at(d0 + timedelta(days=9)), "Çadır")]
    days = [d0 + timedelta(days=i) for i in range(5)]
    assert rental_free(cfg, "Karavan", days, busy) == [1, 1, 0, 1, 2]


def test_rental_first_day_and_input():
    t = date(2030, 1, 1)
    assert rental_first_day({"min_notice": 60}, t) == t
    assert rental_first_day({"min_notice": 1440}, t) == t + timedelta(days=1)
    with pytest.raises(ValidationError):
        RentIn.model_validate({"item": "Karavan", "date_from": "2030-01-02", "date_to": "2030-01-03",
                               "name": "Ali", "phone": "05321112233", "consent": False})


def test_offer_draft_rental_starts_with_one_unit():
    d = offer_draft(defaults("Karavan kiralıyorum", None, "diger"), ["rental"], ["Karavan"])
    assert d["capabilities"] == ["rental", "quote"]
    assert all(x.get("rent_units") == 1 for x in d["services"])


def test_defaults_rental_starts_with_one_unit():
    """Model cagrilmadan acilan taslak (ornegin talepten cevirme) da kiralamada 1 adetle baslar:
    yoksa sayfa kaydedilirken 'kiralik adedini yaz' hatasi cikar."""
    d = defaults("kuaför koltuğu kiralama", None, "kuafor")
    assert "rental" in d["capabilities"] and d["services"]
    assert all(x.get("rent_units") == 1 for x in d["services"])
    assert all("rent_units" not in x for x in defaults("kuaför", None, "kuafor")["services"])
