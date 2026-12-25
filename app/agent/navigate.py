"""Sohbetle gezinme (Sozlesmeler 1.9): "islerim", "hesabim", "rollerim", "ilanlarim" denince ilgili bloklar
sohbetin icine konur; menude aramaya gerek kalmaz.

Hedefler kodda degil, sozlukte durur (db/seed/destinations.json); sitenin herkese acik sayfalari (Hakkımızda, İletişim,
Fiyatlar ...) sayfa listesinden (legal.PAGES) kendiliginden hedef olur ve icerigiyle cevaplanir (answers.py). Kisa ve acik istek kural katmaninda eslesir,
model cagrilmaz (Anayasa 9.2: once ucuz yol); belirsizse model listeden "git" secer, cekirdek ekrani kurar.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from psycopg import AsyncConnection

SEED_PATH = Path(__file__).resolve().parent.parent.parent / "db" / "seed" / "destinations.json"
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")
_SUFFIX = 3   # "islerime", "ilanlarimi": sozcugun sonuna gelebilecek en uzun ek


def _fold(text: str) -> str:
    t = text.replace("İ", "i").replace("I", "ı").lower().translate(_FOLD)
    return " ".join("".join(ch if ch.isalnum() else " " for ch in t).split())


@lru_cache(maxsize=1)
def _book() -> dict:
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    for d in data["destinations"]:
        d["_words"] = sorted({_fold(w) for w in d.get("words") or []}, key=len, reverse=True)
    data["_filler"] = {_fold(w) for w in data.get("filler") or []}
    return data


def destinations() -> list[dict]:
    return _book()["destinations"]


def by_key(key: str | None) -> dict | None:
    return next((d for d in destinations() if d["key"] == key), None)


def for_model() -> list[dict]:
    """Modele giden liste: anahtar, ad ve (yazildiysa) orada ne yapildigi."""
    return [{"key": d["key"], "ad": d["label"], **({"ne": d["about"]} if d.get("about") else {})} for d in destinations()]


@lru_cache(maxsize=1)
def _pages() -> dict[str, str]:
    """Sitenin herkese acik sayfalari: sayfanin adi, basligi ve adresi -> anahtari. Yeni sayfa kendiliginden girer."""
    from app import legal

    return {_fold(w): k for k, p in legal.PAGES.items() for w in (p["title"], p["short"], k)}


def page_of(text: str) -> str | None:
    """Yalniz bir site sayfasinin adini yazan kisa istek ("hakkımızda", "iletişim sayfası"): sayfanin anahtari."""
    said = _fold(text)
    rest = " ".join(w for w in said.split() if w not in _book()["_filler"])
    return _pages().get(said) or _pages().get(rest)


def match(text: str) -> dict | None:
    """Kisa ve acik gezinme istegi ("islerim", "hesabimi goster", "ilanlarima bak"). Dolgu sozcukleri atilir;
    kalan metin bir hedef sozcugune (sonunda kisa bir ekle) denkse o hedef. Baska bir sey varsa (or. "bal stogum
    bitti") eslesmez; karar modele kalir."""
    words = [w for w in _fold(text).split() if w not in _book()["_filler"]]
    if not words or len(words) > 3:
        return None
    rest = " ".join(words)
    for d in destinations():
        for w in d["_words"]:
            if rest == w or (rest.startswith(w) and len(rest) - len(w) <= _SUFFIX and " " not in rest[len(w):]):
                return d
    return None


async def screen(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, verified: bool,
                 dest: dict) -> dict | None:
    """Hedefin bloklarini sohbete konacak ekran olarak kurar. Gosterilecek bir sey yoksa (or. modul kapali,
    randevu yok) None: istek modele birakilir."""
    from app.screens.compose import chat_screen

    head = {"type": "header", "id": "nav_head", "text": dest["label"]}
    src = dest.get("source")
    if src == "jobs":
        from app.agent.jobs import list_jobs

        jobs = await list_jobs(conn, owner_id, limit=20, archived=bool(dest.get("archived")))
        if f := dest.get("filter"):
            jobs = [j for j in jobs if j.get(f)]
        if not jobs:
            return chat_screen([head, {"type": "text", "id": "nav_empty", "text": dest.get("empty") or dest["label"]}])
        items = [{"href": "/is/" + j["intent_id"], "label": j["title"][:120],
                  "sub": " · ".join(x for x in (j.get("role"), j.get("status")) if x)[:120] or None} for j in jobs]
        return chat_screen([head, {"type": "links", "id": "nav_jobs", "items": items}])

    from app.agent.panel import panel

    p = await panel(conn, owner_id, role_edge_id, verified)
    if src == "page":
        if (need := dest.get("needs")) and not p.get(need):
            return None
        return chat_screen([head, {"type": "action", "id": "nav_go", "label": dest["label"], "href": dest["href"]}])
    scr = p.get("screen") or {}
    if tab := dest.get("tab"):
        ids = next((t.get("blocks") or [] for t in scr.get("tabs") or [] if t.get("id") == tab), [])
    else:
        ids = dest.get("blocks") or []
    blocks = [b for b in scr.get("blocks") or [] if b.get("id") in ids]
    if not blocks:
        return None
    return chat_screen([head, *blocks, {"type": "action", "id": "nav_panel", "label": "Panelim'de aç", "href": "/panelim"}])
