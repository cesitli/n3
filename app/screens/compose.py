"""Ekrani kuran katman: kaydin turune, sahibinin actigi modullere ve bakana gore bloklari secer ve siralar.

Kurallar (model yok; ileride model yalniz bu listeden sira/vurgu onerebilir, karar burada kalir):
- Olmayan bolum hic gorunmez (bos liste, kapali yetenek, yorum yoksa yorum blogu yok).
- Yapilabilecekler sahibinin yetenek sirasiyla gelir; ilk etkilesimli blok "primary" vurgulanir.
- Mesaj blogu diger yapilabileceklerden sonra gelir; yorumlar ve diger kayitlar en altta.
- Katalog disi ya da gecersiz blok ekrana girmez (tek blok duser, ekran kalir).
"""
from __future__ import annotations

import logging

from pydantic import TypeAdapter, ValidationError

from app import modules
from app.screens.blocks import Block, Screen

log = logging.getLogger(__name__)
_BLOCK = TypeAdapter(Block)


def _valid(raw: list[dict]) -> list:
    out = []
    for b in raw:
        try:
            out.append(_BLOCK.validate_python(b))
        except ValidationError as e:
            log.warning("ekran blogu dustu (%s): %s", b.get("type"), str(e.errors()[:2])[:300])
    return out


def _place(p: dict | None) -> str:
    p = p or {}
    return " / ".join(x for x in (p.get("city"), p.get("district"), p.get("neighborhood")) if x)


def _hours(biz: dict) -> str | None:
    if not biz.get("open"):
        return None
    br = biz.get("break")
    return f"{biz['open']} - {biz['close']}" + (f" (ara {br['from']}-{br['to']})" if isinstance(br, dict) else "")


def listing_screen(x: dict, *, own: bool = False) -> dict:
    """Kayit sayfasi (/is/<kayit>): isletme sayfasi ya da tekil ilan/talep. x: match.public_listing ciktisi."""
    biz = x.get("business")
    if biz is None and x.get("booking"):   # eski randevu sayfasi: yalniz randevu vardi
        b = x["booking"]
        biz = {"offerings": b.get("services", []), "capabilities": ["booking"], "days_text": b.get("days_text"),
               "open": b.get("open"), "close": b.get("close"), "break": b.get("break"),
               "type_label": b.get("type_label"), "place": b.get("place")}
    return (_business(x, biz, own) if biz is not None else _single(x, own)).model_dump(exclude_none=True)


def chat_screen(raw: list[dict]) -> dict | None:
    """Asistanin sohbete koydugu bloklar (modul eylemlerinin sonucu)."""
    blocks = _valid(raw)
    return Screen(screen="chat.assistant", place="chat", blocks=blocks).model_dump(exclude_none=True) if blocks else None


def _business(x: dict, biz: dict, own: bool) -> Screen:
    p = biz.get("place") or {}
    where = " / ".join(v for v in (p.get("district"), p.get("neighborhood")) if v) or p.get("city")
    rv = x.get("reviews") or {}
    head = [
        {"type": "header", "id": "head", "text": x["title"],
         "subtitle": " · ".join(v for v in (biz.get("type_label"), where) if v) or None},
        *([{"type": "rating", "id": "rating", "avg": rv["avg"], "count": rv["count"]}] if rv.get("count") else []),
        *([{"type": "text", "id": "intro", "text": biz["intro"]}] if biz.get("intro") else []),
        *([{"type": "offerings", "id": "offerings", "items": biz["offerings"]}] if biz.get("offerings") else []),
        {"type": "facts", "id": "facts", "rows": [r for r in (
            {"k": "Çalışma günleri", "v": biz.get("days_text")}, {"k": "Saatler", "v": _hours(biz)},
            {"k": "Konum", "v": _place(p)}) if r["v"]]},
        {"type": "notice", "id": "price_note", "emphasis": "quiet",
         "text": "Fiyatları sayfanın sahibi kendisi yazdı. İstekleri o yanıtlar."},
    ]
    mods = [m for c in biz.get("capabilities", []) if (m := modules.get(c)) and m.public]
    mods = [m for m in mods if not m.last] + [m for m in mods if m.last]   # mesaj her zaman sona yakin
    acts: list[dict] = []
    if not own:
        for m in mods:
            acts += m.public(x)
        for b in acts:   # ilk yapilabilecek one cikar; mesaj tek basinaysa o
            b["emphasis"] = "primary"
            break
    tail = []
    if rv.get("count"):
        tail.append({"type": "reviews", "id": "reviews", "title": "Yorumlar", "data": rv})
    if biz.get("listings"):
        tail.append({"type": "links", "id": "listings", "title": "İlanları", "items": [
            {"href": "/is/" + li["listing_id"], "label": li["title"],
             "sub": "Sunuyor" if li.get("side") == "supply" else "Arıyor"} for li in biz["listings"]]})
    tail.append({"type": "action", "id": "home", "label": "Ben de bir şey halletmek istiyorum", "href": "/"})
    return Screen(screen="listing.business", head=_valid(head), blocks=_valid(acts + tail))


def _single(x: dict, own: bool) -> Screen:
    until = (x.get("until") or "")[:10]
    head = [
        {"type": "header", "id": "head", "text": x["title"],
         "subtitle": ("İlan" if x.get("side") == "supply" else "Talep") + (f" · {until} tarihine kadar yayında" if until else ""),
         "meta": " · ".join(v for v in (x.get("role_label"),
                                        f"{x['age_days']} gün önce" if x.get("age_days") else "bugün") if v)},
        {"type": "facts", "id": "fields", "rows": [{"k": f.get("label", ""), "v": str(f.get("value", ""))}
                                                     for f in x.get("fields") or [] if f.get("label")]}
        if x.get("fields") else {"type": "notice", "id": "fields", "text": "Ayrıntı paylaşılmamış."},
    ]
    acts = [] if own else [{"type": "message", "id": "message", "title": "İlgileniyor musun?", "emphasis": "primary",
                            "help": "Numaranı ve kısa notunu yalnız kayıt sahibine bırakırsın. Sahibi isterse WhatsApp'tan sana döner.",
                            "button": "İlgileniyorum"}]
    acts.append({"type": "action", "id": "home", "label": "Ben de bir şey halletmek istiyorum", "href": "/"})
    return Screen(screen="listing.single", head=_valid(head), blocks=_valid(acts))
