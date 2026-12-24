"""Isin karsi tarafi: hangi isletmeye gidilecegi ture degil, formule bakar (rol x tur x islem x konu; Anayasa 1.1, 1.2).

Tek bir tur eslemesi yetmez: "telefon" + "tamir ettirmek" telefon tamircisidir, "telefon" + "satmak" ikinci el alan
magazadir, "aksam yemegi" + "planlamak" restorandir. Model bunu isin kisa tarifinden (matris: konu ve islem; kullanicinin
cumlesi degil), yalniz rehberde bulunan kategorilerden secer; cekirdek denetler ve yazar (102). Cevap tarifin ozetiyle
saklanir: ayni tarif herkes icin bir kez sorulur, "uyan yok" da cevaptir. Turun kendi eslemesi bu ise uyuyorsa o
kullanilir. Model yoksa ya da cevap veremediyse eski yol (turun eslemesi) calisir.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from uuid import UUID

import psycopg
from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions, catalog
from app.agent import prompts
from app.agent.journeys import kind_label
from app.agent.roles import display
from app.agent.typeplaces import _name
from app.db.pool import detached
from app.llm.client import BudgetExceeded, call_json, get_provider
from app.llm.redact import has_sensitive, redact
from app.places.search import categories, common_categories, intent_type
from app.places.tr import fold

log = logging.getLogger("n3.counterparts")
MAX_CATS = 5
MAX_WORDS = 4
RETRY_S = 60.0                       # model cevap veremediyse ayni tarif bu sure sorulmaz
ASK_S = 60.0                         # cevap uzun surebilir; ekran bunu beklemez (ayri istekle dolar)
_failed: dict[str, float] = {}
_asking: dict[str, asyncio.Event] = {}     # su an sorulan tarif: ikinci istek ayni soruyu sormaz, cevabi bekler


@dataclass(frozen=True)
class Counterpart:
    cats: tuple[str, ...] = ()
    near: tuple[str, ...] = ()       # yedek: yalniz adinda konusu gecen isletme sayilir
    words: tuple[str, ...] = ()
    label: str | None = None         # hepsinin ortak adi
    names: dict[str, str] = field(default_factory=dict, hash=False)     # kategori -> gorunen adi
    by_type: bool = False            # turun kendi eslemesi bu ise uyuyor

    def trade(self) -> catalog.Type | None:
        """Isletme aramasinin bekledigi bicim (places.search)."""
        if not self.cats:
            return None
        return catalog.Type(key="counterpart", label=self.label or "işletme", cats=self.cats, near=self.near, name_words=self.words,
                            places_set=True, places_by_model=True, search_label=self.label, cat_names=self.names)


async def question(conn: AsyncConnection, r: dict, side: str) -> dict | None:
    """Isin modele giden kisa tarifi. Konusu belli olmayan, sayfa kuran ya da hassas iste None (sorulmaz).
    Islemi netlesmemis ama konusu belli is ("telefonum bozuldu") de sorulur: ihtiyaci yeter."""
    from app.agent.jobs import undecided

    c = r.get("constraints") or {}
    kind = c.get("route") or r.get("kind")
    m = c.get("matrix") or {}
    say = lambda v: " ".join(redact(str(v or "")).split())[:80]
    topic = say(m.get("object")) or say(m.get("need"))
    if c.get("sensitive_flag") or not topic or actions.is_setup(kind) or (undecided(kind) and not m.get("object")):
        return None
    act = say(m.get("action")) or None
    role = None if r.get("role_sensitive") else say(display(r.get("role_name"), r.get("role_label")))
    t = await intent_type(conn, r)
    own = catalog.local_trade(t.key) if t else None
    q = {"taraf": "sunan" if side == "supply" else "arayan", "rol": role, "islem": act,
         "islem_turu": None if undecided(kind) else kind_label(kind), **({} if act else {"ihtiyac": say(m.get("need")) or None}),
         "konu": topic, "tur": t.label if t else None,
         "turun_isletmesi": own.local_label if own else None}
    return None if has_sensitive(json.dumps(q, ensure_ascii=False)) else q


def key_of(q: dict) -> str:
    text = json.dumps({k: fold(v) for k, v in q.items()}, sort_keys=True)
    return hashlib.sha256(f"{prompts.COUNTERPART_VERSION}|{text}".encode()).hexdigest()


def pick(data: dict, allowed: set[str], q: dict) -> Counterpart | None:
    """Model cevabindan gecerli kisim: yalniz rehberdeki kategoriler ve kisa kokler. Bicim bozuksa None."""
    raw, back = data.get("kategoriler"), data.get("yedek")
    if not isinstance(raw, dict | list):
        return None
    back = back if isinstance(back, dict | list) else {}
    clean = lambda xs: tuple(c for c in dict.fromkeys(x for x in xs if isinstance(x, str)) if c in allowed)[:MAX_CATS]
    cats = clean(raw)
    near = tuple(c for c in clean(back) if c not in cats) if cats else ()
    said = {**(back if isinstance(back, dict) else {}), **(raw if isinstance(raw, dict) else {})}
    names = {c: n for c in (*cats, *near) if (n := _name(said.get(c)))}
    stems = data.get("ad_kokleri")
    words = tuple(w for w in dict.fromkeys(fold(x) for x in (stems if isinstance(stems, list) else []) if isinstance(x, str))
                  if 3 <= len(w) <= 30)[:MAX_WORDS]
    return Counterpart(cats, near, words, _name(data.get("isletme_adi")),
                       names,
                       data.get("tur_uygun") is True and bool(q["turun_isletmesi"]))


async def _read(conn: AsyncConnection, key: str) -> Counterpart | None:
    cur = await conn.execute("SELECT cats, near, words, label, names, by_type FROM core.counterparts WHERE key = %s", (key,))
    x = await cur.fetchone()
    return Counterpart(tuple(x["cats"]), tuple(x["near"]), tuple(x["words"]), x["label"], x["names"], x["by_type"]) if x else None


async def find(conn: AsyncConnection, owner_id: UUID, r: dict, side: str, *, ask: bool = True) -> tuple[Counterpart | None, bool]:
    """(karsi taraf, sorulmayi bekliyor mu). ask=False iken yalniz kayittakine bakilir."""
    q = await question(conn, r, side)
    if q is None:
        return None, False
    key = key_of(q)
    try:
        async with conn.transaction():
            got = await _read(conn, key)
    except errors.UndefinedTable:    # 102 yuklu degil: turun eslemesi calisir
        return None, False
    if got:
        return got, False
    if get_provider().tier == 0 or time.monotonic() - _failed.get(key, -RETRY_S) < RETRY_S:
        return None, False
    cats = await categories(conn)
    if not cats:
        return None, False
    if not ask:
        return None, True
    if busy := _asking.get(key):
        try:
            await detached(conn, lambda: asyncio.wait_for(busy.wait(), ASK_S))
        except TimeoutError:
            return None, False
        return await _read(conn, key), False
    _asking[key] = done = asyncio.Event()
    try:
        return await _ask(conn, owner_id, r, q, key, cats), False
    finally:
        _asking.pop(key, None)
        done.set()


async def _ask(conn: AsyncConnection, owner_id: UUID, r: dict, q: dict, key: str, cats: list[str]) -> Counterpart | None:
    if len(_failed) > 5000:
        _failed.clear()
    _failed[key] = time.monotonic()   # basarida silinir
    common = await common_categories(conn)
    try:
        # Uzun ve degismeyen liste basta: saglayicinin on bellegi her iste ayni yerden calisir
        data, err = await call_json(conn, owner_id=owner_id, intent_id=r["id"], purpose="counterpart",
                                    prompt_version=prompts.COUNTERPART_VERSION, system=prompts.COUNTERPART_SYSTEM,
                                    user=json.dumps({"yaygin": common, "seyrek": [c for c in cats if c not in common], "is": q}, ensure_ascii=False), timeout_s=ASK_S)
    except BudgetExceeded:
        return None
    got = pick(data, set(cats), q) if data else None
    if got is None:
        log.info("isin karsi tarafi secilemedi: %s", err)
        return None
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.counterpart_set(%s, %s::text[], %s::text[], %s::text[], %s, %s, %s)",
                               (key, list(got.cats), list(got.near), list(got.words), got.label, Jsonb(got.names), got.by_type))
    except psycopg.Error as e:        # kategori o arada rehberden cikti
        log.info("isin karsi tarafi yazilmadi: %s", e)
        return None
    _failed.pop(key, None)
    return got
