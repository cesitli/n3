"""Modul kaydi: yetenek listesi, form secenekleri, model istemi ve sayfa bloklari tek kayittan gelir."""
import app.main  # noqa: F401  (araclari kayda alir)
from app import modules
from app.agent import booking, prompts
from app.agent.intents import OfferOut
from app.tools.registry import list_tools


def test_page_capabilities_come_from_registry():
    assert booking.CAPABILITIES == modules.page_keys() == ("booking", "order", "rental", "quote")
    assert [o["id"] for o in modules.form_options(role=False)] == list(modules.page_keys())
    assert modules.form_options(role=True)[0]["label"] == "Görüşme randevusu isteyebilsin"
    prof = booking.page_profile(False, None, None)
    assert [o["id"] for o in prof["modules"]] == list(modules.page_keys())


def test_prompt_lists_every_page_module_and_no_placeholder():
    assert "<MODULLER>" not in prompts.CONVERSE_SYSTEM
    for k in modules.page_keys():
        assert f'"{k}" (' in prompts.CONVERSE_SYSTEM


def test_offer_filter_follows_registry():
    assert OfferOut.model_validate({"capabilities": ["rental", "wallet", "reviews"]}).capabilities == ["rental"]


def test_module_tools_exist():
    TOOLS = {t.name for t in list_tools()}
    for m in modules.REGISTRY.values():
        for t in m.tools:
            assert t in TOOLS, f"{m.key}: kayitli olmayan arac {t}"


def test_manifest_has_no_data():
    keys = {k for m in modules.manifest() for k in m}
    assert keys == {"key", "label", "kind", "summary", "status", "tools", "actions", "faces"}
