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
from app.cards.core_cards import tl
from app.orgs.agent_page import public_facts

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
    page = public_facts(x)
    more = {o.get("name"): " · ".join(str(v) for v in (o.get("detail"), f"{o['minutes']} dk" if o.get("minutes") else None) if v)
            for o in [*(biz.get("offerings") or []), *((x.get("booking") or {}).get("services") or [])]}
    items = [" · ".join(str(v) for v in (i["name"], more.get(i["name"]), f"{tl(i['price_try'])}{' / ' + i['unit'] if i.get('unit') else ''}" if i.get("price_try") is not None else None) if v)[:120]
             for i in [*page["items"], *((x.get("rental") or {}).get("items") or [])]]
    ways = {"adres": "address", "telefon": "phone"}
    has = [k for k, v in ways.items() if (biz.get("contact") or {}).get(v)]
    rv = x.get("reviews") or {}
    out = {"bilgiler": dict(list(rows.items())[:MAX_FACTS]), "metin": str(x.get("text") or biz.get("intro") or "")[:MAX_TEXT], "sunulanlar": items[:MAX_ITEMS],
           "calisma": page["hours"], "yer": page["where"] or " / ".join(str(v) for k in ("city", "district") if (v := (x.get("area") or {}).get(k))), "satin_alma": _order(x.get("order") or {}),
           "teklif": _bid(x.get("bidding")),
           "secenekler": [f"{o.get('label')}: {', '.join(map(str, o.get('values') or []))}"[:200] for o in (x.get("product") or {}).get("options") or []],
           "kampanyalar": [" · ".join(str(p[k]) for k in ("title", "text", "until") if p.get(k))[:200] for p in x.get("promos") or []],
           "yorumlar": {"puan": rv["avg"], "sayi": rv["count"], "son": [str(r["note"])[:160] for r in rv["items"] if r.get("note")][:3]} if rv.get("count") else None,
           "iletisim": f"{' ve '.join(has)} sayfada yazıyor" if has else None}      # numara ve adres modele gitmez, sayfada durur
    return {k: v for k, v in out.items() if v}


def _bid(b: dict | None) -> dict | None:
    """Sureli teklif toplayan ilan (140): en yuksek teklif, siradaki en az tutar, bitis."""
    if not b:
        return None
    low = b.get("best") == "low"
    return {"yontem": "ters ihale, en düşük teklif kazanır" if low else "açık artırma, en yüksek teklif kazanır", "durum": "sürüyor" if b["status"] == "open" else "bitti", "teklif_sayisi": b["bids"], "biter": b["ends_at"],
            **({"en_dusuk" if low else "en_yuksek": tl(b["top"])} if b.get("top") else {}), **({"en_cok_teklif" if low else "en_az_teklif": tl(b["next"])} if b.get("next") else {}), "kosullar": b["terms"]}


def _order(o: dict) -> dict:
    """Karttan satilan kaydin kosullari: ne kadar, nasil gelir, ne zaman kargolanir, iadesi nasil."""
    goods = [i for i in o.get("items") or [] if i.get("name")][:MAX_ITEMS]
    one = goods[0].get("price_try") if len(goods) == 1 else None      # tek kalem: kargoyla ne tutar, model hesaplamasin
    out = {"stok": {i["name"][:80]: f"{i['available']} {i.get('unit') or 'adet'}" if i["available"] else "tükendi" for i in goods if i.get("available") is not None},
           "teslim": [str(d.get("label")) + (f": {tl(d['fee_try'])}" + (f" (1 adet, toplam {tl(one + d['fee_try'])})" if one else "") if d.get("fee_try") else "") for d in o.get("delivery") or []],
           "kosullar": {t["k"]: t["v"] for t in o.get("terms") or []}, "satici": (o.get("seller") or {}).get("title")}
    return {k: v for k, v in out.items() if v}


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
