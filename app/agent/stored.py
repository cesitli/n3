"""Model yokken kartlar kayitlardan kurulur (Sozlesmeler 5.3); kodda secenek, soru ya da tur listesi yoktur.

- Yol karti ("Ne yapmak istiyorsun?"): secenekleri etkin islemler (kind='action', app/actions.py). Yeni bir islem
  sozluge eklenince burada kendiliginden gorunur.
- Soru karti: isin tur x islem sablonu (templates.py), turun kayitli secim alanlari (katalog) ve ayni turde baska
  kullanicilarin en cok verdigi cevaplar (options.py). Kayit yoksa uydurulmaz: tek, istege bagli bir ayrinti kutusu gosterilir.
"""
from __future__ import annotations

from app import actions
from app.agent import listing_card, options, settle, templates
from app.agent.journeys import routes
from app.cards.schema import ModelCardDraft, SingleSelect
from app.catalog import get as catalog_type
from app.places.trades import trade_for

MAX_ASK = 2                 # bir kartta en cok iki kisa soru (sohbet istemiyle ayni)
MIN_VALUES = 2
ROUTE_LABEL = "Ne yapmak istiyorsun?"
DETAIL_ID = "detail"
_NEXT = [{"id": "next", "kind": "submit", "label": "Devam"}]


def guess(text: str) -> str | None:
    """Model yokken cumleden islem anahtari: once platformun kendi cumlesi (directory.said), sonra islemlerin kendi kokleri, yoksa cumledeki tur (or. "Klimam
    soğutmuyor" -> klima servisi) hangi yerinde yapilan islemde kullaniliyorsa o. Bulunamazsa None."""
    from app import directory   # dongusel ice aktarmayi onler

    if own := directory.said(text):
        return own[0]
    g = actions.guess(text)
    if g:
        return g[0]
    return next((k for k in routes() if actions.is_local(k) and actions.is_typed(k) and trade_for(text, k)), None)


def picked(answers: list[dict]) -> str | None:
    """Kullanicinin yol sorusuna verdigi cevap hangi islem: secenek islem anahtariysa o, degilse secenegin metni
    ("Hizmet vermek", "Diğer: fatura kesmek") acikca bir islemi soyluyorsa o."""
    for a in reversed(answers):
        if not (a.get("decides") or a.get("id") == settle.ROUTE_ID):
            continue
        raw = a.get("raw")
        if isinstance(raw, str) and (raw in routes() or actions.is_setup(raw)):
            return raw
        g = actions.guess(str(a.get("value") or ""))
        if g and g[1]:
            return g[0]
    return None


def route_draft(text: str, subject: str | None = None, *, must: bool = False) -> ModelCardDraft:
    """Isin yolu belli degil. must: listedekilerden biri secilmeli (baska yol yok, ozete bagsiz is konmaz)."""
    g = guess(text) if text else None
    opts = actions.choices(g)
    return ModelCardDraft.model_validate({
        "title": subject[:80] if subject else "Önce şunu netleştirelim",
        "prefill": {settle.ROUTE_ID: g} if any(o["id"] == g for o in opts) else {},
        "components": [{"type": "single_select", "id": settle.ROUTE_ID, "label": ROUTE_LABEL, "decides": True,
                        "required": True, "allow_other": not must, "options": opts}],
        "actions": _NEXT})


async def question_draft(conn, kind: str, c: dict, items: list[templates.Item] | None = None) -> ModelCardDraft:
    """Isin yolu belli, model yok: kayitli sorular; yoksa tek ayrinti kutusu."""
    answers = c.get("answers") or []
    t = catalog_type(c.get("type"))
    known, skip = await options.known(conn, c), templates.skip(items or [])
    comps = templates.components(items or [], c, kind, known)
    have = {x.id for x in comps} | skip
    if t and kind in t.routes:
        comps += [listing_card.field_component(f) for f in listing_card.open_fields(t.key, answers)
                  if f.type in ("choice", "multi") and f.options and f.id not in have]
        have |= {x.id for x in comps}
    for k in known:
        if k["id"] not in have and len(k["degerler"]) >= MIN_VALUES:
            comps.append(SingleSelect(type="single_select", id=k["id"], label=k["soru"], required=False,
                                      options=listing_card.option_list(k["degerler"], listing_card.MAX_SINGLE)))
    left = [x for x in comps if not settle.known(x, c, kind)]
    texts = [x for x in left if x.type == "text"]
    left = [x for x in left if x.type != "text" or x is texts[0]][:MAX_ASK]   # kartta en cok bir yazi alani
    if left:
        return ModelCardDraft.model_validate({"title": actions.get(kind).label, "actions": _NEXT,
                                              "components": [x.model_dump(by_alias=True) for x in left]})
    return ModelCardDraft.model_validate({
        "title": actions.get(kind).label, "subtitle": "Kısaca yaz; istemezsen boş bırakıp devam et.",
        "components": [{"type": "text", "id": DETAIL_ID, "label": "Ayrıntılar (isteğe bağlı)", "required": False,
                        "max_len": 280}],
        "actions": _NEXT})
