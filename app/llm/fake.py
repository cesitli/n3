"""Internetsiz, kural tabanli saglayici (katman 0). Gelistirme ve testler icin.

API anahtari yokken sistemin uctan uca calismasini saglar. Cikti, gercek modelle
ayni sozlesmeye (JSON) uyar; boylece dogrulama yolu da test edilir.
"""
from __future__ import annotations

import json

from app.llm.base import LLMResult

_RULES = [
    (("tamir", "usta", "tesisat", "boya", "elektrik", "montaj", "temizlik", "nakliye", "tadilat"), "get_service"),
    (("sat",), "sell_asset"),
    (("kirala", "kira"), "rent"),
    (("al", "arıyorum", "ariyorum"), "buy"),
]


class FakeProvider:
    name = "fake"
    tier = 0

    async def complete_json(self, system: str, user: str, *, purpose: str) -> LLMResult:
        if purpose == "intent_parse":
            low = user.lower()
            kind = next((k for words, k in _RULES if any(w in low for w in words)), "get_service")
            out = {"kind": kind, "goal_summary": user.strip()[:200] or "Yardım talebi", "facts": {}}
        elif purpose == "render_card":
            out = {
                "title": "Birkaç kısa soru",
                "components": [
                    {"type": "single_select", "id": "urgency", "label": "Ne zaman lazım?", "required": True,
                     "options": [{"id": "today", "label": "Bugün"}, {"id": "this_week", "label": "Bu hafta"},
                                 {"id": "flexible", "label": "Acelem yok"}]},
                    {"type": "location", "id": "area", "label": "Nerede?", "required": True,
                     "radius_options": [5, 10, 25]},
                    {"type": "range", "id": "budget", "label": "Bütçe beklentiniz (isteğe bağlı)",
                     "min": 0, "max": 50000, "step": 500, "unit": "TL"},
                    {"type": "text", "id": "note", "label": "Eklemek istediğiniz", "required": False, "max_len": 280},
                ],
                "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
            }
        else:
            out = {}
        return LLMResult(text=json.dumps(out, ensure_ascii=False), provider=self.name, model="rules-v0",
                         input_tokens=0, output_tokens=0, cost_usd=0.0)
