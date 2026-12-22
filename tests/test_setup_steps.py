"""Kurulum kisa kart adimlari ve modul onerisi (plan adimi E)."""
import app.main  # noqa: F401  (katalog ve araclar yuklenir)
from app import actions, modules
from app.agent.booking import (
    DELIVERY_LABELS,
    defaults,
    page_profile,
    page_types,
    suggested_caps,
)
from app.screens.setup import days_short, setup_steps


def test_steps_come_from_modules():
    assert modules.step_needs() == {"hours": ["booking"], "delivery": ["order"], "rental": ["rental"]}
    assert modules.setup_steps(["quote"]) == ["page", "offer", "caps", "place", "publish"]
    assert modules.setup_steps(["order", "quote"]) == ["page", "offer", "caps", "delivery", "place", "publish"]
    assert "hours" in modules.setup_steps(["booking"]) and "rental" in modules.setup_steps(["rental"])
    assert len(modules.setup_steps(["booking", "quote"])) == 6   # randevu ayarlari ve ekip saat adiminda
    assert [o["id"] for o in modules.form_options(role=True) if o.get("goods")] == ["order", "rental"]
    assert modules.setup_steps(None) == list(actions.page_setup().steps)


def test_suggest_by_type_and_words():
    assert suggested_caps("kuafor") == ["booking", "quote"]
    assert suggested_caps("diger", "Karavan kiralıyorum") == ["rental", "quote"]
    assert suggested_caps("diger", "Ev yapımı pasta yapıyorum") == ["order", "quote"]
    assert suggested_caps(None, "") == ["booking", "quote"]          # ipucu yok: eski varsayilan
    assert modules.suggest(frozenset(), "") == ["quote"]              # mesaj hep son ve hep onerilir
    assert defaults("Karavan kiralıyorum", None, "diger")["capabilities"] == ["rental", "quote"]
    assert all("suggested" in t for t in page_types(None, role=False, text="Selin Kuaför") if t["key"] != "diger")


def test_step_summaries_and_conditions():
    s = {"business_name": "Selin Kuaför", "business_type": "kuafor", "capabilities": ["booking", "quote"],
         "services": [{"name": "Saç kesimi", "minutes": 30, "price_try": 300}, {"name": "Fön", "minutes": 30}],
         "days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "19:00", "break": {"from": "12:30", "to": "13:30"},
         "step": 30, "capacity": 2, "horizon_days": 14, "min_notice": 60,
         "place": {"city": "Samsun", "district": "Terme"}}
    st = {x["id"]: x for x in setup_steps(s, page_profile(False, "İşletme", "kuafor"), type_label="Kuaför",
                                          delivery_labels=DELIVERY_LABELS, published=False)}
    assert list(st) == list(actions.page_setup().steps)
    assert st["page"]["summary"] == "Selin Kuaför · Kuaför" and st["page"]["done"]
    assert st["offer"]["summary"] == "2: Saç kesimi, Fön · 1 fiyatlı"
    assert st["hours"]["summary"].startswith("Pzt–Cmt 09:00–19:00 · ara 12:30–13:30 · 30 dk aralık") and st["hours"]["on"]
    assert st["hours"]["summary"].endswith("aynı anda 2")
    assert st["delivery"]["needs"] == ["order"] and not st["delivery"]["on"]
    assert st["place"]["summary"] == "Terme / Samsun"
    assert not st["publish"]["done"]
    empty = {x["id"]: x for x in setup_steps({"capabilities": ["quote"]}, page_profile(True, "Muhtarlık", None),
                                             type_label=None, delivery_labels=DELIVERY_LABELS, published=False)}
    assert not empty["page"]["done"] and not empty["offer"]["done"] and not empty["place"]["done"]
    assert not empty["hours"]["on"]
    assert empty["caps"]["title"].endswith("ne yapabilsin?")


def test_days_short():
    assert days_short([1, 2, 3, 4, 5]) == "Pzt–Cum"
    assert days_short([6, 7]) == "Cmt, Paz"
    assert days_short([1, 3]) == "Pzt, Çar"
