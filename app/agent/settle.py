"""Tekrar soru ve dayanaksiz bilgi denetimi (Sozlesmeler 1.1, 5): model onerir, cekirdek kullanicinin yazdigina bakar.

- Modelin "bunu biliyorum" dedigi deger (facts, prefill) yalniz kullanicinin kendi yazdiginda ya da sectiginde
  geciyorsa bilgi sayilir. Gecmiyorsa cevap yerine konmaz: soru yine sorulur, deger en cok on-dolgu olur.
- Kullanicinin acikca soyledigi, cevapladigi ya da gorup bos biraktigi soru ikinci kez sorulmaz. Cumleden alinan
  cevap "stated" isaretiyle cevaplara girer; ozette gorunur ve "Düzelt" ile degisir.

Kural butun tur ve islemler icin birdir; burada sektor, tur ya da islem adi yazmaz.
"""
from __future__ import annotations

import re
from typing import Any

from app import actions
from app.agent import listing_card
from app.agent.journeys import routes
from app.cards import core_cards
from app.cards.schema import DISPLAY_ONLY, MAX_QUESTIONS, ModelCardDraft
from app.places.tr import fold

ROUTE_ID = "category"      # "Ne yapmak istiyorsun?" sorusunun bilesen kimligi (stored.route_draft)
MAX_SAID, MAX_SHOWN = 10, 40
SAME_OPTIONS = 0.6         # secenekleri bu oranda ayni olan soru, baska sozcuklerle yazilmis ayni sorudur
_SOFT = {"k": "g", "p": "b", "t": "d"}
_NUM_GAP = re.compile(r"(?<=\d)[.\s](?=\d{3}\b)")
_BIG = ((re.compile(r"(\d+)\s*milyon\b", re.IGNORECASE), 1_000_000), (re.compile(r"(\d+)\s*bin\b", re.IGNORECASE), 1_000))
_MONEY = re.compile(r"\b(?:tl|lira\w*|try)\b|₺", re.IGNORECASE)   # tutar, para birimiyle yazildiysa tutardir
# Yer adinin ardindaki yonelme / ayrilma eki ("Atakum'dan Ilkadim'a"): isin yeri degil, guzergahtir
_TO_FROM = r"\s?(?:dan|den|tan|ten|a|e|ya|ye|na|ne)\b"


# ---------------------------------------------------------------------------
# Dayanak: deger kullanicinin yazdiginda geciyor mu
# ---------------------------------------------------------------------------
def said(c: dict) -> str:
    """Kullanicinin bu iste kendi yazdiklari: ilk cumle, sohbete ekledikleri, serbest metin cevaplari."""
    parts = [c.get("first_message"), *(c.get("said") or []),
             *(a.get("value") for a in c.get("answers") or [] if a.get("free_text"))]
    return " \n ".join(str(p) for p in parts if p)


def note(c: dict, text: str) -> dict:
    """Is surerken sohbete yazilan mesaj (maskelenmis) dayanak olarak iste tutulur."""
    return {**c, "said": [*(c.get("said") or []), text][-MAX_SAID:]}


def _numbers(text: str) -> set[float]:
    t = _NUM_GAP.sub("", text)
    out = {float(n) for n in re.findall(r"\d+", t)}
    for rx, k in _BIG:
        out |= {float(n) * k for n in rx.findall(t)}
    return out


def backed(value: Any, text: str) -> bool:
    """Degerin butun sozcukleri metinde ayni sirada, yan yana geciyor mu (cekim eki sayilmaz). Evet / hayir gibi
    tek basina anlam tasimayan degerin dayanagi aranamaz: yok sayilir."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        return float(value) in _numbers(text)
    want, have = fold(str(value)).split(), fold(text).split()
    if not want or want in (["evet"], ["hayir"], ["var"], ["yok"], ["diger"]):
        return False
    return any(all(_same(w, h) for w, h in zip(want, have[i:i + len(want)], strict=True))
               for i in range(len(have) - len(want) + 1))


def _same(want: str, have: str) -> bool:
    if want.isdigit() or have.isdigit() or len(want) < 3:
        return want == have
    return have.startswith(want) or (want[-1] in _SOFT and have.startswith(want[:-1] + _SOFT[want[-1]]))


def split_facts(facts: dict, c: dict, remembered: list[str] | None = None) -> tuple[dict, dict]:
    """(dayanakli, dayanaksiz). Dayanakli: kullanicinin yazdiginda, sectigi cevapta ya da onayladigi hafizada gecen."""
    text = " \n ".join([said(c), *(str(a.get("value")) for a in c.get("answers") or []), *(remembered or [])])
    ok, no = {}, {}
    for k, v in facts.items():
        (ok if backed(v, text) else no)[k] = v
    return ok, no


def stated_place(c: dict, *, exact: bool = False) -> dict | None:
    """Isi acan cumlede ya da sohbette yazilan il / ilce. exact: il ve ilce ikisi de acikca yaziliysa ve bir guzergah
    ("Atakum'dan") degilse doner; yalniz bu, soru yerine gecen cevap olabilir."""
    from app.places import areas
    from app.places.search import resolve_place

    text = " \n ".join(str(x) for x in (c.get("first_message"), *(c.get("said") or [])) if x)
    known = [{"city": x, "district": d, "n": 1} for x in areas.cities() for d in areas.districts(x)]
    p = resolve_place(text, known) if known and text else None
    if not p:
        return None
    if exact:
        t = f" {fold(text)} "
        d = fold(p.get("district"))
        if not d or f" {fold(p['city'])}" not in t or re.search(rf"\b{re.escape(d)}{_TO_FROM}", t):
            return None
    return {"area_id": p["city"], **({"district": p["district"]} if p.get("district") else {})}


# ---------------------------------------------------------------------------
# Ayni soru mu
# ---------------------------------------------------------------------------
def _opts(comp: Any) -> list[str]:
    return [fold(o.label) for o in getattr(comp, "options", None) or []]


def shown(c: dict, components) -> list[dict]:
    """Karttaki sorularin izi (kimlik, soru, secenekler); kart cevaplaninca ise yazilir (flow.answer_card)."""
    old = [x for x in c.get("shown") or [] if x["id"] not in {y.id for y in components}]
    return [*old, *({"id": x.id, "q": fold(x.label), "o": _opts(x)} for x in components
                    if x.type not in DISPLAY_ONLY)][-MAX_SHOWN:]


def _seen(comp: Any, c: dict) -> bool:
    q, o = fold(comp.label), set(_opts(comp))
    if any(a.get("id") == comp.id or fold(a.get("label")) == q for a in c.get("answers") or []):
        return True
    for s in c.get("shown") or []:
        if s["id"] == comp.id or s["q"] == q:
            return True
        prev = set(s["o"])
        # Sayi secenekleri (1, 2, 3...) baska sorularda da aynidir; yalniz sozcuklu secenekler karsilastirilir
        if len(o) >= 3 and len(prev) >= 3 and any(re.search("[a-z]{3}", x) for x in o) \
                and len(o & prev) / len(o | prev) >= SAME_OPTIONS:
            return True
    return comp.id in (c.get("asked") or [])


def _route_known(comp: Any, kind: str | None) -> bool:
    """Isin yolu belli iken yeniden sorulan "ne yapmak istiyorsun?" (secenekleri islemler, biri isin kendisi)."""
    if kind not in routes() or comp.type != "single_select":
        return False
    if comp.id == ROUTE_ID:
        return True
    hits = {g[0] for o in comp.options if (g := actions.guess(o.label)) and g[1]}
    return kind in hits and len(hits) >= 2


def known(comp: Any, c: dict, kind: str | None = None) -> bool:
    """Bu soru cevaplandi, gosterilip gecildi ya da isin yolu zaten belli."""
    return _seen(comp, c) or _route_known(comp, kind)


def fresh(draft: ModelCardDraft, c: dict, kind: str | None = None) -> bool:
    """Kartta daha once cevaplanmamis ve gosterilmemis en az bir soru var mi."""
    return any(x.type not in DISPLAY_ONLY and not known(x, c, kind) for x in draft.components)


# ---------------------------------------------------------------------------
# Karti sadelestir
# ---------------------------------------------------------------------------
def _value(comp: Any, facts: dict, prefill: dict) -> Any:
    if comp.id in prefill:
        return prefill[comp.id]
    q = fold(comp.label)
    return next((v for k, v in facts.items() if k == comp.id or fold(k.replace("_", " ")) == q), None)


def _stated(comp: Any, value: Any, text: str) -> Any:
    """Bilesenin kabul ettigi ve kullanicinin acikca yazdigi deger; yoksa None."""
    if value is None or getattr(comp, "decides", False) \
            or comp.type not in ("single_select", "multi_select", "number", "text"):
        return None
    v = listing_card.prefill_value(comp, value)
    if v is None or v == "":
        return None
    if comp.type in ("single_select", "multi_select"):
        labels = {o.id: o.label for o in comp.options}
        picked = [labels[x] for x in (v if isinstance(v, list) else [v])]
        return v if all(backed(x, text) for x in picked) else None
    if comp.type == "number" and (comp.max is not None and v > comp.max
                                  or fold(comp.unit) in listing_card.MONEY_UNITS and not _MONEY.search(text)):
        return None
    if comp.type == "text" and len(v) > comp.max_len:
        return None
    return v if backed(v, text) else None


def answer(comp: Any, value: Any) -> dict:
    """Cumleden alinan cevap; ozette gorunur, "Düzelt" ile degisir."""
    return {"id": comp.id, "label": getattr(comp, "short", None) or comp.label,
            "value": core_cards.describe_answer(comp, {"state": "answered", "value": value}),
            "shared": comp.type != "text", "free_text": comp.type == "text", "raw": value, "type": comp.type,
            "stated": True, "comp": comp.model_dump(mode="json", by_alias=True, exclude_none=True)}


def reopen(draft: ModelCardDraft, answers: list[dict]) -> ModelCardDraft:
    """"Düzelt": cumleden alinan ve modelin karta koymadigi cevaplar da on-dolu sorulur (kullanici onlari hic bir
    kartta gormedi). Kart siniri dolarsa kalan ozette durur ve bir sonraki duzeltmede gelir."""
    comps = [x.model_dump(mode="json", by_alias=True, exclude_none=True) for x in draft.components]
    prefill, have = dict(draft.prefill), {x["id"] for x in comps} | {fold(x["label"]) for x in comps}
    for a in answers:
        x = a.get("comp")
        if not a.get("stated") or not x or x["id"] in have or fold(x["label"]) in have \
                or sum(y["type"] not in DISPLAY_ONLY for y in comps) >= MAX_QUESTIONS \
                or x["type"] in ("text", "location") and any(y["type"] == x["type"] for y in comps):
            continue
        comps.append(x)
        prefill[x["id"]] = a["raw"]
    return ModelCardDraft.model_validate({**draft.model_dump(mode="json", by_alias=True, exclude_none=True),
                                          "components": comps, "prefill": prefill})


def settle(draft: ModelCardDraft, c: dict, kind: str | None, facts: dict) -> tuple[ModelCardDraft | None, list[dict]]:
    """Karttan zaten bilinen sorulari cikarir. Donus: (kalan kart ya da None, cumleden alinan yeni cevaplar)."""
    text, keep, got = said(c), [], []
    one_place = sum(x.type == "location" for x in draft.components) == 1
    for x in draft.components:
        if x.type in DISPLAY_ONLY:
            keep.append(x)
        elif known(x, c, kind):
            continue
        elif c.get("redo"):   # kullanici ozeti duzeltiyor: cumleden cevap alinmaz
            keep.append(x)
        elif x.type == "location" and one_place and (p := stated_place(c, exact=True)):
            got.append(answer(x, p))
        elif x.type != "location" and (v := _stated(x, _value(x, facts, draft.prefill), text)) is not None:
            got.append(answer(x, v))
        else:
            keep.append(x)
    if not any(x.type not in DISPLAY_ONLY for x in keep):
        return None, got
    ids = {x.id for x in keep}
    return draft.model_copy(update={"components": keep,
                                    "prefill": {k: v for k, v in draft.prefill.items() if k in ids}}), got
