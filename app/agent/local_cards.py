"""Hassas isler icin yerel (modelsiz) kartlar (Anayasa 8.2, 16.1 katman 0).

Riza verilmis ozel nitelikli islerde metin dis modele gitmez. Konu burada kuralla taninir ve
o konuya uygun somut secenekli kart cekirdekte kurulur. Kart yine CardEnvelope dogrulamasindan gecer.
Konular, sozcukleri ve kartlar kodda degil `db/seed/local_cards.json` icindedir (app/lexicon.py).
"""
from __future__ import annotations

from app.cards.schema import ModelCardDraft
from app.lexicon import LOCAL

_SUBMIT = [{"id": "next", "kind": "submit", "label": "Devam"}]

LOCAL_REPLY = LOCAL.reply


def _draft(body: dict) -> ModelCardDraft:
    return ModelCardDraft.model_validate({**body, "actions": _SUBMIT})


# Acilista her kart bir kez dogrulanir: bozuk sozluk kullaniciya gitmeden once yakalanir.
for _, _body in LOCAL.cards:
    _draft(_body)
_draft(LOCAL.fallback)


def local_draft(text: str) -> ModelCardDraft:
    body = next((b for rx, b in LOCAL.cards if rx.search(text or "")), LOCAL.fallback)
    return _draft(body)
