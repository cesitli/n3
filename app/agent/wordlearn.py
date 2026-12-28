"""Sozden ogrenme (125): insanlarin bir isi hangi sozcuklerle anlattigi ve o isin neyle sonuclandigi.

Yeni isin anlatimindan sozcuklerin yalniz basi alinir ("klimam", "klimayı" -> "klima"); is gerceklesen bir sonucla
kapaninca veritabani bunlari islem ve ture sayar (core.word_finish). 5 farkli kiside gorulen bag yeni gelene ipucu olur:
model varken baglama girer ("ogrenilen"), model yokken kural bulamadigi islemi ve turu bununla bulur. Karar yine
cekirdekte ve modeldedir; kisinin kendi sozu ve gecmisi once gelir (prompts.py).

Kisisel bilgi girmez: ad, yer, sayi ve baglanti ayiklanir, ozel nitelikli sozcuk gecen anlatim hic yazilmaz.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

import psycopg
from psycopg import AsyncConnection

from app import actions
from app.catalog import get as catalog_type
from app.llm.redact import has_sensitive
from app.places.tr import fold

log = logging.getLogger("n3.wordlearn")

STEM, MAX_WORDS, SHOWN = 5, 16, 3
SURE = 0.7            # model yokken karar yerine gecen ipucunun payi


@dataclass(frozen=True)
class Hint:
    action: str
    type: str | None
    n: int
    share: float
    weight: float


@lru_cache(maxsize=1)
def _places() -> frozenset[str]:
    from app.places import areas

    return frozenset(w for c in areas.cities() for x in (c, *areas.districts(c)) for w in fold(x).split())


def words(text: str, names: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Anlatimdaki sozcuklerin basi (en cok 16); ozel nitelikli sozcuk varsa bos."""
    from app.privacy.anonymize import scrub   # app.privacy akisi ice aktarir: dongu olmasin

    if not text or has_sensitive(text):
        return []
    clean = re.sub(r"\[[^\]]*\]", " ", scrub(text, names))
    out = [w[:STEM] for w in fold(re.sub(r"['’]\w+", " ", clean)).split() if len(w) >= 3 and w.isalpha() and w not in _places()]
    return list(dict.fromkeys(out))[:MAX_WORDS]


async def observe(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> int:
    """Yeni isin sozcukleri yazilir. Hata isi durdurmaz (savepoint icinde)."""
    from app.privacy.anonymize import known_names

    try:
        async with conn.transaction():
            if not (ws := words(text, await known_names(conn, owner_id))):
                return 0
            cur = await conn.execute("SELECT core.word_observe(%s, %s::text[]) AS n", (intent_id, ws))
            return int((await cur.fetchone())["n"] or 0)
    except psycopg.Error as e:
        log.warning("sozcukler yazilamadi: %s", e)
        return 0


async def hints(conn: AsyncConnection, text: str) -> list[Hint]:
    """Bu sozlerle anlatilan isler neye cikti, en guclusu once. Turu belli olan, ayni islemin genel ipucunun yerine gecer."""
    if not (ws := words(text)):
        return []
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.word_hints(%s::text[])", (ws,))
            rows = [Hint(**r) for r in await cur.fetchall()]
    except psycopg.Error as e:
        log.warning("ogrenilen sozler okunamadi: %s", e)
        return []
    rows = [r for r in rows if actions.get(r.action) is not None and (r.type is None or catalog_type(r.type) is not None)]
    typed = {r.action for r in rows if r.type}
    return [r for r in rows if r.type or r.action not in typed][:SHOWN]


def sure(found: list[Hint]) -> Hint | None:
    """Model yokken kullanilabilecek kadar belirgin ipucu: payi yuksek ve baska bir islemle yarismiyor."""
    if not found or found[0].share < SURE:
        return None
    return None if any(h.action != found[0].action for h in found[1:]) else found[0]


def for_model(found: list[Hint]) -> list[dict]:
    return [{"niyet": h.action, **({"tur": catalog_type(h.type).label} if h.type else {}), "kisi": h.n} for h in found]
