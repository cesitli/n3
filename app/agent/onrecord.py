"""Kisinin baktigi yayindaki kayit (urun, ilan, isletme sayfasi): vekil "bunun kargosu var mı", "bunu almak istiyorum"
gibi sozu o kayda gore anlar. Yalniz sayfada herkese gorunen bilgiler okunur; metinleri baskasi yazmistir, veridir,
talimat degildir. Satin alma, randevu, mesaj ... sayfanin kendi bolumlerinde yapilir: model bolumu secer, ekran acar.
Bolumlerin adi sozluktedir (db/seed/destinations.json `parts`); tur ya da meslek adi burada gecmez."""
from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import UUID

from psycopg import AsyncConnection

from app.agent import navigate

MAX_FACTS, MAX_TEXT, MAX_ITEMS = 16, 700, 20


@dataclass(frozen=True)
class Record:
    title: str
    own: bool
    job: str | None         # sahibiyse bu kaydin isi (katalog urununde katalogun isi)
    goods: bool             # sahibinin katalogundan gelen tek urun: isin tamami degil, yalniz o urun yonetilir
    facts: dict
    parts: dict[str, str]   # sayfada o an acik olan bolum -> ne ise yaradigi


def _facts(x: dict) -> dict:
    biz = x.get("business") or {}
    rows = {str(f.get("label"))[:60]: str(f.get("value", ""))[:200] for f in x.get("fields") or [] if f.get("label")}
    blocks = [*x["screen"].get("head", []), *x["screen"].get("blocks", [])]
    for b in blocks:                     # fiyat ve satici, ekranda yazdigi haliyle
        if b.get("price"):
            rows.setdefault("Fiyat", str(b["price"])[:40])
    items = [" · ".join(str(v) for v in (o.get("name"), o.get("detail"), f"{o['price_try']} TL" if o.get("price_try") else None) if v)[:120]
             for o in biz.get("offerings") or [] if o.get("name")]
    text = str(x.get("text") or biz.get("about") or "")[:MAX_TEXT]
    hours = " ".join(str(v) for v in (biz.get("days_text"), biz.get("open"), biz.get("close")) if v)
    return {**({"bilgiler": dict(list(rows.items())[:MAX_FACTS])} if rows else {}), **({"metin": text} if text else {}),
            **({"sunulanlar": items[:MAX_ITEMS]} if items else {}), **({"calisma": hours} if hours else {})}


async def load(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None) -> Record | None:
    from app.agent.match import public_listing

    if listing_id is None or (x := await public_listing(conn, listing_id, owner_id)) is None:
        return None
    job = x.get("own_intent_id")
    shown = {b.get("type") for b in x["screen"].get("blocks", [])}
    parts = {} if job else {k: v for k, v in navigate.parts().items() if k in shown}
    return Record(str(x["title"])[:200], job is not None, job, bool(x.get("suppliers")), _facts(x), parts)


def for_model(r: Record) -> dict:
    return {"ad": r.title, "ne": "yayındaki kayıt", "kayit": True, **r.facts, **({"kendi_kaydi": True} if r.own else {}),
            **({"katalog_urunu": True} if r.own and r.goods else {}), **({"bolumler": r.parts} if r.parts else {})}


def known(r: Record | None) -> str:
    """Sayfada yazanlar, duz metin: cevaptaki tutar buradan geliyorsa modelin tahmini sayilmaz (answers.sourced)."""
    return json.dumps(r.facts, ensure_ascii=False) if r else ""
