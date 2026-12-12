"""Anayasa 8.2 (v1.2): rizali ozel nitelikli veri modele yalniz aktarim dayanagiyla gider."""
import pytest

from app.agent.split import single_pending
from app.config import get_settings
from app.llm import client, transfer


class _Ext:
    tier = 3
    name = "dis"


@pytest.fixture
def ext(monkeypatch):
    monkeypatch.setattr(client, "_provider", _Ext())
    monkeypatch.setattr(transfer, "get_provider", lambda: _Ext())
    s = get_settings()
    old = s.llm_transfer_basis
    yield s
    s.llm_transfer_basis = old


def test_no_basis_blocks_external(ext):
    ext.llm_transfer_basis = "none"
    assert not transfer.special_data_allowed()
    assert not transfer.may_send({"sensitive_flag": True, "consent_model": True})
    assert transfer.may_send({"sensitive_flag": False})


@pytest.mark.parametrize("basis", ["standard_contract", "adequacy", "domestic"])
def test_basis_allows_with_consent(ext, basis):
    ext.llm_transfer_basis = basis
    assert transfer.special_data_allowed()
    assert transfer.may_send({"sensitive_flag": True, "consent_model": True})
    assert not transfer.may_send({"sensitive_flag": True})  # riza yoksa yine gitmez


def test_unknown_basis_is_none(ext):
    ext.llm_transfer_basis = "riza"
    assert transfer.transfer_basis() == "none"
    assert not transfer.special_data_allowed()


def test_single_sensitive_message_asks_consent(ext):
    ext.llm_transfer_basis = "standard_contract"
    out = single_pending("kızımın dişleri ağrıyor, iyi bir diş kliniği lazım")
    assert out["items"] == [] and len(out["pending"]) == 1
    p = out["pending"][0]
    assert p["category"] == "health" and p["ai"] is True and p["role_key"]
    assert any(r["key"] == p["role_key"] for r in out["roles"])
