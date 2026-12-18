from app.agent.outputs import _amount


def test_amount_formats_provider_price():
    assert _amount(12500) == "12.500 ₺"
    assert _amount("7500,4") == "7.500 ₺"


def test_amount_ignores_non_numbers():
    assert _amount(None) is None
    assert _amount("anlaşılır") is None
    assert _amount(0) is None
