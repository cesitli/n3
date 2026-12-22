"""Platformun kendi cumleleri (giris sayfasi dugmeleri, ornekler) model olmadan da dogru isleme ve ture gider."""
from app import directory, equation
from app.agent import stored
from app.catalog import SERVICE_ROUTES
from app.places.trades import trade_for


def test_every_page_button_is_understood_without_model():
    kotu = []
    for t in directory.page_types():
        for s in directory.starts(t, "Samsun", "Atakum"):
            g = equation.guess(s["text"])
            if ((g.get("journey") or {}).get("key"), (g.get("type") or {}).get("key")) != (s["journey"], t.key):
                kotu.append(s["text"])
            if stored.guess(s["text"]) != s["journey"]\
                    or s["journey"] in SERVICE_ROUTES and t.cats and trade_for(s["text"], s["journey"]).key != t.key:
                kotu.append("is: " + s["text"])
    assert not kotu, kotu[:5]


def test_free_text_still_uses_stems():
    assert directory.said("Klimam soğutmuyor") is None
    assert equation.guess("Klimam soğutmuyor")["type"]["key"]
