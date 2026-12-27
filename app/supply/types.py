"""Tedarikcinin kategorisi sitede hangi ture girer (Anayasa 13.19).

Dosya okununca bir kez modele sorulur: yalniz kategori adlari ve sitedeki tur adlari gider (urun, fiyat ve tedarikci gitmez).
Turler taksonomiden gelir, kodda tur adi yoktur. Eslenen katalogla saklanir, sonraki okumalarda yalniz yeni kategori
sorulur. Model cevap vermezse kategori adla eslenir (supply.type_for) ve sonraki okumada yeniden sorulur. Satici degistirebilir.
"""
from __future__ import annotations

import asyncio
import json
import logging
from uuid import UUID

from app import catalog, supply
from app.agent import prompts
from app.db.pool import owner_tx
from app.llm.client import BudgetExceeded, call_json
from app.places.tr import fold

log = logging.getLogger("n3.supply")

AT_A_TIME = 80              # bir soruda kategori
TOGETHER = 4                # ayni anda soru
MOST = 40                   # bir okumada en cok soru; kalani sonraki okumada


def _names(types: list[catalog.Type]) -> list[str]:
    label = {t.key: t.label for t in types}
    up = lambda t: next((label[p] for p in t.parents if p in label), None) if t is not types[0] else None  # noqa: E731
    return [t.label + (f" ({u})" if (u := up(t)) else "") for t in types]


def picked(data: dict | None, cats: list[str], types: list[catalog.Type]) -> dict[str, str]:
    """Modelin cevabi -> {kategori: tur}. Tur adiyla gelir (numara kayabiliyor); sorulmayan kategori ve listede olmayan tur
    alinmaz."""
    got = data.get("esleme") if isinstance(data, dict) else None
    keys: dict[str, str] = {}
    for t, name in zip(types, _names(types)):
        keys.setdefault(fold(t.label), t.key)
        keys.setdefault(fold(name), t.key)
    said = {c: got.get(str(n)) for n, c in enumerate(cats)} if isinstance(got, dict) else {}
    return {c: keys[fold(v)] for c, v in said.items() if isinstance(v, str) and fold(v) in keys}


async def match(owner: UUID, intent_id: UUID, cats: list[str], have: dict[str, str]) -> dict[str, str]:
    types = supply.product_types()
    keys, now = {t.key for t in types}, set(cats)
    out = {c: k for c, k in have.items() if c in now and k in keys}
    ask = [c for c in cats if c and c not in out]
    if not ask or len(types) < 2:
        return out
    names, gate = _names(types), asyncio.Semaphore(TOGETHER)

    async def one(part: list[str]) -> dict[str, str]:
        async with gate:
            try:
                async with owner_tx(owner) as conn:
                    data, err = await call_json(conn, owner_id=owner, intent_id=intent_id, purpose="catalog_types", think=False, prompt_version=prompts.CATALOG_TYPES_VERSION,
                                                system=prompts.CATALOG_TYPES_SYSTEM, user=json.dumps({"turler": names, "kategoriler": [f"{n}: {c}" for n, c in enumerate(part)]}, ensure_ascii=False))
            except BudgetExceeded:
                return {}
            except Exception:                      # esleme olmasa da urunler okunur
                log.exception("kategori turu sorulamadi")
                return {}
        if err:
            log.info("kategori turu eslenemedi: %s", err)
        return picked(data, part, types)
    for _ in range(2):                             # cevapsiz kalan ya da uydurma tur yazilan kategori bir kez daha sorulur
        parts = [ask[i:i + AT_A_TIME] for i in range(0, len(ask), AT_A_TIME)][:MOST]
        for r in await asyncio.gather(*(one(p) for p in parts)):
            out |= r
        ask = [c for c in ask if c not in out]
    return out
