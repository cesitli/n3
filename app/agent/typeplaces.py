"""Turun yerel isletme kategorileri: elle yazilmaz, model secer (cekirdek denetler; Anayasa 1.1, 1.2).

Isletme kategorisi olmayan bir turde ("otomobil") arayan bir is acilinca model, rehberde
gercekten bulunan kategorilerden (core.place_categories) bu isi yapan ya da bu urunu satan isletmeleri secer; secim
turun kaydina yazilir ve herkes icin gecerlidir. Tur basina tek cagri: "uyan yok" da kayda gecer. Eslemesi olan ture
(tohum, yonetici) dokunulmaz. Modele yalniz turun adi gider, kullanicinin yazdigi gitmez.
"""
from __future__ import annotations

import json
import logging
import time
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app import catalog
from app.agent import prompts
from app.cards.schema import _check_text
from app.llm.client import BudgetExceeded, call_json
from app.llm.redact import has_sensitive
from app.places.search import categories

log = logging.getLogger("n3.types")
MAX_CATS = 4
RETRY_S = 600.0                      # model cevap veremediyse ayni tur bu sure sorulmaz
_failed: dict[str, float] = {}


def missing(t: catalog.Type) -> bool:
    """Isletme aranabilir ama hangi isletmelere bakilacagi belirlenmemis tur (aramaya kapali turler haric). Tohumdaki alt
    tur elle yazilmis ustununkini kullanir (berber -> kuafor); modelin sectigi ust esleme alt ture sorulmasini engellemez."""
    if t.places_set or catalog.search_policy(t.key) == "never":
        return False
    up = catalog.local_trade(t.key)
    return up is None or t.by_model or up.places_by_model


def _name(v) -> str | None:
    """Isletmelerin listede gorunen kisa adi; gecersizse None (o zaman turun adi gorunur)."""
    label = " ".join(str(v or "").split())
    try:
        _check_text(label)
    except ValueError:
        return None
    return label if 2 <= len(label) <= 40 and not has_sensitive(label) else None


def pick(data: dict, allowed: set[str], routes: frozenset[str] = frozenset()) -> tuple[list[str], dict[str, dict], str | None] | None:
    """Model cevabindan gecerli kisim: yalniz listedeki kategoriler (genel ve isleme ozel) ve kisa bir ad. Bicim bozuksa None."""
    raw = data.get("overture")
    if not isinstance(raw, list):
        return None
    clean = lambda xs: [c for c in dict.fromkeys(x for x in xs if isinstance(x, str)) if c in allowed][:MAX_CATS]
    cats = clean(raw)
    by = data.get("isleme_gore")
    by = {k: {"cats": got, **({"label": name} if (name := _name(v.get("isletme_adi"))) else {})} for k, v in by.items()
          if k in routes and isinstance(v, dict) and isinstance(v.get("overture"), list) and (got := clean(v["overture"])) and got != cats} \
        if cats and isinstance(by, dict) else {}
    return cats, by, _name(data.get("isletme_adi"))


async def save(conn: AsyncConnection, key: str, cats: list[str], routes: dict[str, dict], label: str | None) -> bool:
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.type_set_places(%s, %s::text[], %s, %s)", (key, cats, Jsonb(routes), label))
        return True
    except psycopg.Error as e:   # 100 yuklu degil ya da kategori o arada rehberden cikti
        log.info("turun isletme kategorisi yazilmadi (%s): %s", key, e)
        return False


async def ensure(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, t: catalog.Type | None) -> None:
    """Turun eslemesi yoksa simdi secilir ve yazilir. Secilemezse sessizce gecer: isletme onerisi eskisi gibi cikmaz."""
    if t is None or not missing(t) or time.monotonic() - _failed.get(t.key, -RETRY_S) < RETRY_S:
        return
    if (now := await catalog.reload(conn, t.key)) is None or now.places_set:   # baska bir istek ya da isci secmis
        return
    cats = await categories(conn)
    if not cats:   # rehber bos ya da 100 yuklu degil
        return
    _failed[t.key] = time.monotonic()   # ayni anda ikinci cagri yapilmaz; basarida silinir
    ctx = {"tur": t.label, "ust_turler": [x.label for k in catalog.path(t.key)[1:] if (x := catalog.get(k))],
           "sozcukler": list(t.words or t.item_words)[:8], "islemler": sorted(t.routes), "overture": cats}
    try:
        data, err = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="type_places",
                                    prompt_version=prompts.PLACES_VERSION, system=prompts.PLACES_SYSTEM,
                                    user=json.dumps(ctx, ensure_ascii=False))
    except BudgetExceeded:
        return
    got = pick(data, set(cats), t.routes) if data else None
    if got is None:
        log.info("turun isletme kategorisi secilemedi (%s): %s", t.key, err)
    elif await save(conn, t.key, *got):
        _failed.pop(t.key, None)
        await catalog.reload(conn, t.key)
