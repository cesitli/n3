"""Vekil plani ve is karti: cekirdek kurallari (veritabani gerekmez)."""
from app.agent.jobs import _known, plan_steps, status_line


def _st(steps):
    return [s["status"] for s in steps]


def test_plan_follows_phase():
    assert _st(plan_steps("collect", 0, 0, "get_service")) == ["done", "now", "next", "next", "next"]
    assert _st(plan_steps("confirm", 0, 0, "get_service")) == ["done", "done", "now", "next", "next"]
    assert _st(plan_steps("pick_providers", 0, 0, "get_service")) == ["done", "done", "done", "now", "next"]
    assert _st(plan_steps("awaiting_quotes", 3, 0, "get_service")) == ["done", "done", "done", "done", "now"]


def test_plan_wording_by_route_and_quotes():
    assert "alıcılardan" in plan_steps("collect", 0, 0, "sell_asset")[3]["label"]
    assert "ustalardan" in plan_steps("collect", 0, 0, "get_service")[3]["label"]
    assert plan_steps("awaiting_quotes", 2, 2, "get_service")[-1]["label"].startswith("2 teklif")


def test_status_line():
    assert status_line("awaiting_quotes", 3, 0).startswith("3 bağlantı")
    assert status_line("awaiting_quotes", 3, 1) == "1 teklif geldi."
    assert "eksik" in status_line("collect", 0, 0)


def test_known_answers_then_model_facts_as_proposals():
    cons = {"answers": [{"id": "a", "label": "Oda sayısı", "value": "3", "shared": True},
                        {"id": "b", "label": "Not", "value": "", "shared": False}],
            "facts": {"oda_sayısı": "3", "semt": "Kadıköy", "acil": True}}
    k = _known(cons)
    assert [x["label"] for x in k] == ["Oda sayısı", "semt"]  # bos cevap, tekrar ve bool atlanir
    assert k[0]["shared"] is True and k[0]["source"] == "answer"
    assert k[1]["shared"] is False and k[1]["source"] == "understood"  # modelin anladigi karsi tarafa gitmez
