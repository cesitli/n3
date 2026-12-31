"""Satan / sunan tarafin sorulari (072): kartlar tur katalogundan ve islem sozlugunden kurulur.

Model soruyu onerir, cekirdek bicimini belirler:
- Konum: yaricap sorulmaz (kaydin yeri bellidir). Cevredeki kolayliklar turun alanidir (or. gayrimenkul).
- Tutar: islemin tutar sorusu (actions.money_question) tek sayi girisidir; "Fiyatı sonra konuşalım" kacisi
  sozlukten gelir. Modelin aralik (kaydirici) onerisi buna cevrilir. Tutari yalniz kullanici yazar.
- Turun alani (catalog.listing_fields) ayni secenek ve birimle sorulur; modelin kendi secenekleri yerine katalogdaki.
Modelin sormadigi alanlar ozetten once tek cekirdek kartinda sorulur (details_draft); hepsi istege baglidir.

Burada hicbir sektor, tur ya da islem adi yazmaz.
"""
from __future__ import annotations

import re
from typing import Any

from app import actions
from app.cards.schema import MAX_QUESTIONS, ModelCardDraft, MultiSelect, Number, SingleSelect, Text
from app.catalog import MONEY_UNITS, FieldDef, Type, kind_for, listing_fields, open_action
from app.places.tr import fold

MONEY_MAX = 100_000_000_000
MAX_SINGLE, MAX_MULTI = 8, 10      # kart bilesenlerinin secenek siniri (app/cards/schema.py)
DETAILS_TITLE = "Birkaç ayrıntı kaldı"
DETAILS_SUB = "İlanda görünür; bilmediğini boş bırakabilirsin."
DETAILS_REPLY = "Son birkaç ayrıntı kaldı; sonra özeti göstereceğim."


def applies(kind: str | None) -> bool:
    return actions.is_listing(kind) and actions.supply(kind)


def item_type(kind: str | None, *texts: str | None) -> Type | None:
    """Satilan / sunulan seyin turu: once modelin adlandirdigi nesne, sonra cumle. Yalniz bu islemde kullanilabilen
    kalem turleri; o isi yapan meslek ("evimi satmak" -> emlakci) degil."""
    if not applies(kind) and not open_action(kind):
        return None
    for t in texts:
        ty = kind_for(t) if t else None
        if ty is not None and ty.allows(kind):
            return ty
    return None


def _key(label: str) -> str:
    k = fold(label).replace(" ", "_")[:40] or "secenek"
    return k if k[0].isalpha() else ("s_" + k)[:40]


def option_list(labels: tuple[str, ...], limit: int) -> list[dict]:
    out, seen = [], set()
    for x in labels:
        k = re.sub(r"[^a-z0-9_]", "", _key(x)) or "secenek"
        base, n = k, 2
        while k in seen:
            k, n = f"{base[:36]}_{n}", n + 1
        seen.add(k)
        out.append({"id": k, "label": x[:60]})
    return out[:limit]


def field_component(f: FieldDef):
    """Katalog alanindan kart bileseni (istege bagli)."""
    base = {"id": f.id, "label": f.label, "required": False}
    if f.type == "choice" and f.options:
        return SingleSelect(type="single_select", options=option_list(f.options, MAX_SINGLE), **base)
    if f.type == "multi" and f.options:
        return MultiSelect(type="multi_select", options=option_list(f.options, MAX_MULTI), **base)
    if f.type == "number":
        return Number(type="number", min=0, unit=f.unit, **base)
    return Text(type="text", max_len=80, **base)


def money_component(q: dict) -> Number:
    """Islemin tutar sorusu: tek sayi, TL."""
    return Number(type="number", id=q["id"], label=q["label"], short=q.get("short"), required=False,
                  min=0, max=MONEY_MAX, unit="TL", later_label=q.get("later"))


def _is_money(c: Any, q: dict) -> bool:
    if c.id == q["id"] or c.id.startswith(q["id"] + "_"):
        return c.type in ("range", "number", "single_select", "text")
    return c.type == "range" and bool(set(fold(c.unit or "").split()) & MONEY_UNITS or (c.unit or "").strip() == "₺")


def prefill_value(comp: Any, v: Any) -> Any:
    """Modelin on-dolgusu bilesene uyuyorsa (secenek id'si ya da adi, sayi) korunur; uymuyorsa atilir."""
    if comp.type == "number":
        if isinstance(v, str) and v.strip().isdigit():
            v = int(v)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= (comp.min or 0) else None
    if comp.type in ("single_select", "multi_select"):
        by = {o.id: o.id for o in comp.options} | {fold(o.label): o.id for o in comp.options}
        vals = [by[k] for x in (v if isinstance(v, list) else [v]) if isinstance(x, str) and (k := x if x in by else fold(x)) in by]
        if not vals:
            return None
        return vals[0] if comp.type == "single_select" else list(dict.fromkeys(vals))
    return v if comp.type == "text" and isinstance(v, str) else None


def _build(comps: list, prefill: dict, title: str, subtitle: str | None, acts: list) -> ModelCardDraft:
    return ModelCardDraft.model_validate({"title": title, "subtitle": subtitle, "components": [
        c.model_dump(by_alias=True) for c in comps], "prefill": prefill, "actions": acts})


def fit(draft: ModelCardDraft, kind: str | None, type_key: str | None) -> ModelCardDraft:
    """Modelin karti -> ayni sorular, bicimi veriden."""
    if not applies(kind):
        return draft
    q, fields = actions.money_question(kind), {f.id: f for f in listing_fields(type_key)}
    comps, prefill, texts = [], {}, 0
    for c in draft.components:
        new = c
        if c.type == "location":
            new = c.model_copy(update={"radius_options": []})
        elif q and _is_money(c, q):
            new = money_component(q)
        elif c.id in fields:
            f = fields[c.id]
            # Secenegi katalogda olmayan alanda (or. marka) modelin somut secenekleri yazdirmaktan iyidir
            new = c.model_copy(update={"label": f.label, "required": False}) \
                if f.type == "text" and c.type in ("single_select", "multi_select") else field_component(f)
        if new.type == "text":
            texts += 1
        if any(x.id == new.id for x in comps) or (new.type == "text" and texts > 1):
            continue
        comps.append(new)
        if c.id in draft.prefill:
            v = draft.prefill[c.id] if new is c or c.type == "location" else prefill_value(new, draft.prefill[c.id])
            if v is not None:
                prefill[new.id] = v
    return _build(comps, prefill, draft.title, draft.subtitle, [a.model_dump() for a in draft.actions])


def _asked(f_id: str, label: str, answers: list[dict]) -> bool:
    n = fold(label)
    for a in answers:
        i = str(a.get("id") or "")
        if i == f_id or i.startswith(f_id + "_") or (i and f_id.startswith(i + "_")) or fold(str(a.get("label") or "")) == n:
            return True
    return False


def open_fields(type_key: str | None, answers: list[dict]) -> list[FieldDef]:
    return [f for f in listing_fields(type_key) if not _asked(f.id, f.label, answers)]


def model_fields(type_key: str | None, answers: list[dict]) -> list[dict]:
    """Modele giden soru listesi: turun cevaplanmamis alanlari."""
    return [{"id": f.id, "soru": f.label, **({"birim": f.unit} if f.unit else {}),
             **({"secenekler": list(f.options), "cok_secim": f.type == "multi"} if f.options else {})}
            for f in open_fields(type_key, answers)]


_ORDER = {"multi": 0, "choice": 0, "number": 1, "text": 2}


def details_draft(kind: str | None, type_key: str | None, answers: list[dict], facts: dict,
                  seen: set[str] | None = None, rare: set[str] | None = None) -> ModelCardDraft | None:
    """Ozetten once kalan alanlar tek kartta: once dokunarak secilenler, sonra sayi, sonra yazi; en sonda tutar.
    Kullanicinin cumlede soyledigi (facts) on-dolu gelir. seen: gosterilip bos birakilan alanlar (yeniden sorulmaz).
    rare: cok kisinin gorup az kisinin yanitladigi alanlar (templates.py), sorulmaz. Kalan yoksa None."""
    if not applies(kind):
        return None
    q = actions.money_question(kind)
    if q and _asked(q["id"], q.get("short") or q["label"], answers):
        q = None
    room = MAX_QUESTIONS - (1 if q else 0)
    left, text_used = [], False
    skip = (seen or set()) | (rare or set())
    for f in sorted((x for x in open_fields(type_key, answers) if x.id not in skip), key=lambda x: _ORDER.get(x.type, 2)):
        comp = field_component(f)
        if comp.type == "text":
            if text_used:
                continue
            text_used = True
        left.append(comp)
    # Yalniz sayi / yazi kaldiysa ayri kart acilmaz: isin ozu zaten soruldu
    if not q and not any(c.type in ("single_select", "multi_select") for c in left):
        return None
    comps = left[:room] + ([money_component(q)] if q else [])
    if not comps:
        return None
    prefill = {c.id: v for c in comps if c.id in facts and (v := prefill_value(c, facts[c.id])) is not None}
    return _build(comps, prefill, DETAILS_TITLE, DETAILS_SUB, [{"id": "next", "kind": "submit", "label": "Devam"}])
