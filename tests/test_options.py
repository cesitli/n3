"""Secenekler kullanimla buyur (app/agent/options.py, 010_type_options.sql)."""
from app.agent import options
from app.agent.intents import _model_context
from app.cards.schema import MultiSelect, SingleSelect


def _single(cid, label, opts):
    return SingleSelect(type="single_select", id=cid, label=label,
                        options=[{"id": f"o{i}", "label": o} for i, o in enumerate(opts)])


def test_key_folds_spelling():
    assert options.key("iPhone 13") == options.key("IPHONE-13") == options.key("iphone13") == "iphone13"
    assert options.key("Şişli Çağ") == "sislicag"


def test_observations_select_dependent_and_other():
    marka = _single("marka", "Marka", ["Apple", "Samsung"])
    model = _single("model", "Model", ["iPhone 13", "iPhone 14"])
    prior = [{"id": "marka", "label": "Marka", "value": "Apple", "type": "single_select", "free_text": False}]
    obs = options.observations([model], {"model": {"state": "answered", "value": "o0"}}, prior)
    assert obs == [{"field": "model", "field_label": "Model", "k": "iphone13", "label": "iPhone 13",
                    "under_field": "marka", "under_k": "apple"}]
    # ilk cevapta ust alan yok
    obs = options.observations([marka], {"marka": {"state": "answered", "value": "o1"}}, [])
    assert obs == [{"field": "marka", "field_label": "Marka", "k": "samsung", "label": "Samsung"}]
    # Diger: kullanicinin yazdigi deger isaretlenir
    obs = options.observations([marka], {"marka": {"state": "other", "value": None, "other_text": "Xiaomi"}}, [])
    assert obs[0]["other"] is True and obs[0]["k"] == "xiaomi"


def test_observations_skip_private_and_unknown():
    marka = _single("marka", "Marka", ["Apple"])
    for text in ("0532 123 45 67", "kanser tedavisi", "www.ornek.com"):
        assert options.observations([marka], {"marka": {"state": "other", "other_text": text}}, []) == []
    assert options.observations([marka], {"marka": {"state": "unknown", "value": None}}, []) == []
    # serbest metinli ust cevap bagimlilik kurmaz
    prior = [{"id": "x", "value": "Diğer: Ahmet", "type": "single_select", "free_text": True}]
    obs = options.observations([marka], {"marka": {"state": "answered", "value": "o0"}}, prior)
    assert "under_field" not in obs[0]


def test_observations_multi():
    c = MultiSelect(type="multi_select", id="hizmet", label="Hizmet",
                    options=[{"id": "a", "label": "Kesim"}, {"id": "b", "label": "Fön"}])
    obs = options.observations([c], {"hizmet": {"state": "answered", "value": ["a", "b"]}}, [])
    assert [o["k"] for o in obs] == ["kesim", "fon"]


def _row(field, k, label, n, uf="", uk="", fl=None):
    return {"field": field, "field_label": fl or field.title(), "k": k, "label": label,
            "under_field": uf, "under_k": uk, "n": n}


def test_assemble_filters_by_parent_and_skips_answered():
    rows = [
        _row("marka", "apple", "Apple", 9), _row("marka", "samsung", "Samsung", 5),
        _row("model", "iphone13", "iPhone 13", 4, "marka", "apple"),
        _row("model", "iphone14", "iPhone 14", 6, "marka", "apple"),
        _row("model", "galaxys23", "Galaxy S23", 7, "marka", "samsung"),
    ]
    # marka henuz yok: model alani (yalniz bagli degerleri var) gelmez, marka gelir
    assert options.assemble(rows, []) == [{"id": "marka", "soru": "Marka", "degerler": ["Apple", "Samsung"]}]
    ans = [{"id": "marka", "value": "Apple", "type": "single_select", "free_text": False}]
    assert options.assemble(rows, ans) == [
        {"id": "model", "soru": "Model", "degerler": ["iPhone 14", "iPhone 13"], "bagli": "marka"}]


def test_model_context_carries_options_only_when_known():
    ctx = _model_context(None, "telefonumu satacagim", None)
    assert "secenekler" not in ctx
    ctx = _model_context(None, "x", None, known=[{"id": "marka", "soru": "Marka", "degerler": ["Apple"]}])
    assert ctx["secenekler"][0]["degerler"] == ["Apple"]
