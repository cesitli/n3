"""Isletme sahibini model anlar: modelin onerisi (yetenek + sunulanlar) suzulur ve forma islenir."""
import asyncio
import json

from app.agent.booking import defaults, offer_draft
from app.agent.intents import OfferOut, TurnOut
from app.llm.fake import FakeProvider


def test_offer_out_filters():
    o = OfferOut.model_validate({"capabilities": ["order", "wallet", "order", "quote"],
                                 "items": ["Doğum günü pastası", "Kurabiye 250 TL", "x", "Ara 0532 111 22 33"]})
    assert o.capabilities == ["order", "quote"]
    assert o.items == ["Doğum günü pastası"]


def test_turn_out_offer_optional():
    t = TurnOut.model_validate({"reply": "Tamam", "kind": "offer_booking", "ready": False, "card": None})
    assert t.offer is None


def test_offer_draft_caps_and_items():
    d = offer_draft(defaults("Ev yapımı pasta yapıyorum", None, "diger"), ["order"], ["Pasta", "Kurabiye"])
    assert d["capabilities"] == ["order", "quote"]
    names = [s["name"] for s in d["services"]]
    assert "Pasta" in names and "Kurabiye" in names
    assert all(s["minutes"] is None for s in d["services"] if s["name"] in ("Pasta", "Kurabiye"))


def test_offer_draft_keeps_defaults_without_model():
    d = offer_draft(defaults("Kuaförüm", None), None, None)
    assert d["capabilities"] == ["booking", "quote"]


def _converse(text: str) -> dict:
    r = asyncio.run(FakeProvider().complete_json("", json.dumps({"ilk_cumle": text}), purpose="converse"))
    return json.loads(r.text)


def test_fake_offer():
    out = _converse("Pastanem var, siparişleri buradan almak istiyorum, müşteriler sipariş versin")
    assert out["kind"] == "offer_booking" and "order" in out["offer"]["capabilities"]
    assert _converse("Saç kestirmek için randevu almak istiyorum")["kind"] != "offer_booking"
