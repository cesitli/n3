"""Sablonlar (079): her tur x islem icin sorular kullanimla olusur ve ogrenir.

Kodda ya da tohumda soru listesi yoktur. Model bir soruyu onerir, kullanici karti yanitlar; soru o turun ve islemin
sablonuna yazilir. Sonraki islerde model once sablondaki sorulari gorur ("sablon"), model yokken kart dogrudan sablondan
kurulur (stored.py). Yeni soru once yalniz onu goren kullaniciya doner; 5 farkli kullanici yanitlayinca ya da yonetici
onaylayinca herkese acilir. Ise yarayan soru one gecer, hep bos birakilan duser (kural veritabaninda: core.template_get).
Yonetici (080, app/admin/templates.py) soruyu onaylar, duzenler, ekler ya da kapatir: yazdigi soru aynen sorulur ve one
gecer; kapattigi soru sablondan da modelin ve katalogun kartindan da cikar.

Uydurma denetimi: soru bicimi izin listesinden (KINDS), kisisel bilgi ve ozel nitelikli konu hic sorulmaz
ve yazilmaz, tutar ve hukuk sorusu yalniz yonetici onayiyla sablona girer (db/seed/question_guard.json). Islemin kendi
sorulari ve katalog alanlari zaten tanimlidir; onlarin yalniz kullanimi sayilir.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter, ValidationError

from app import actions
from app.agent import listing_card, options, settle
from app.cards.schema import DISPLAY_ONLY, Component, ModelCardDraft, is_other_label
from app.catalog import listing_fields, open_action, path
from app.lexicon import GUARD, LOCAL
from app.llm.redact import has_sensitive, redact
from app.places.tr import fold

log = logging.getLogger("n3.templates")

# Sablona girebilen soru bicimleri. Konum, kisi secimi, fotograf, onay gibi bilesenleri cekirdek kurar.
KINDS = ("single_select", "multi_select", "number", "range", "date", "date_range", "capacity_picker", "text")
_KEEP = {"number": ("unit", "min", "max"), "range": ("unit", "min", "max", "step"), "capacity_picker": ("min", "max"),
         "text": ("max_len",), "multi_select": ("max_select",)}
MAX_MODEL = 10
_COMP: TypeAdapter = TypeAdapter(Component)


@dataclass(frozen=True)
class Item:
    id: str
    label: str
    comp: dict
    status: str      # proposed | active | archived (yonetici kapatti)
    source: str      # model | catalog | admin
    rare: bool       # cok kisi gordu, az kisi yanitladi

    def component(self, learned: list[str] | None = None) -> Any | None:
        """Kart bileseni; learned: ayni turde baska kullanicilarin en cok sectigi degerler (once gelir)."""
        d = {k: v for k, v in self.comp.items() if k != "options"}
        if "options" in self.comp:
            limit = listing_card.MAX_SINGLE if d.get("type") == "single_select" else listing_card.MAX_MULTI
            seen: dict[str, str] = {}
            own = self.comp["options"]      # yoneticinin secenekleri once, modelinkinde kullanicilarin sectikleri once
            for x in [*own, *(learned or [])] if self.source == "admin" else [*(learned or []), *own]:
                seen.setdefault(options.key(x), x)
            d["options"] = listing_card.option_list(list(seen.values()), limit)
        return _valid(self.id, self.label, d)


def _valid(cid: str, label: str, d: dict) -> Any | None:
    try:
        return _COMP.validate_python({**d, "id": cid, "label": label, "required": False})
    except ValidationError as e:
        log.warning("sablon sorusu atlandi (%s): %s", cid, e.errors()[:1])
        return None


def build(cid: str, label: str, comp: dict) -> Any | None:
    """Kayittaki bicimden (secenekler duz metin) kart bileseni; kurulamiyorsa None."""
    return Item(cid, label, comp, "active", "admin", False).component()


# ---------------------------------------------------------------------------
# Denetim
# ---------------------------------------------------------------------------
def _texts(comp: Any) -> str:
    return " \n ".join([comp.label, getattr(comp, "help", None) or "", *(o.label for o in getattr(comp, "options", None) or [])])


def _own(comp: Any, kind: str | None, type_key: str | None) -> bool:
    """Islemin kendi sorusu ya da turun katalog alani mi (tanimi veride, denetlenmis)."""
    return comp.id in {q["id"] for q in actions.questions(kind)} | {f.id for f in listing_fields(type_key)}


def forbidden(comp: Any) -> bool:
    """Kisisel bilgi ya da ozel nitelikli konu soran soru."""
    return refused(_texts(comp))


def refused(t: str) -> bool:
    """Bu metin kisisel bilgi ya da ozel nitelikli konu soruyor mu (karttaki soru, randevu formunun sorusu)."""
    return bool(GUARD.never.search(t)) or has_sensitive(t) or any(s.rx.search(t) for s in LOCAL.sensitive)


def hold(comp: Any) -> str | None:
    """Tutar ya da hukuk sorusu: sablona yalniz yonetici onayiyla girer."""
    t = _texts(comp)
    return next((k for k, rx in GUARD.hold if rx.search(t)), None) \
        or ("money" if "₺" in t or fold(getattr(comp, "unit", None)) in listing_card.MONEY_UNITS else None)


def guard(draft: ModelCardDraft, kind: str | None, type_key: str | None) -> ModelCardDraft | None:
    """Modelin kartindan sorulamayacak sorulari cikarir; soru kalmadiysa None."""
    keep = [x for x in draft.components if x.type in DISPLAY_ONLY or _own(x, kind, type_key) or not forbidden(x)]
    if len(keep) < len(draft.components):
        log.warning("modelin sordugu %d soru karttan cikarildi (kisisel / ozel nitelikli)", len(draft.components) - len(keep))
    return _only(draft, keep)


# ---------------------------------------------------------------------------
# Okuma
# ---------------------------------------------------------------------------
def _scope(kind: str | None, type_key: str | None) -> list[str] | None:
    """Sablonun turleri (kendisi ve ustleri). None: tur baglanan islemde tur henuz yok, sablon da yok."""
    if not actions.get(kind):
        return None
    if not actions.is_typed(kind):
        return []
    return list(path(type_key)) or ([] if open_action(kind) else None)      # her ture acik islemde tur gelene kadar islemin kendi sorulari


async def load(conn: AsyncConnection, kind: str | None, type_key: str | None) -> list[Item]:
    types = _scope(kind, type_key)
    if types is None:
        return []
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.template_get(%s::text[], %s)", (types, kind))
            return [Item(r["field"], r["label"], r["comp"], r["status"], r["source"], r["rare"])
                    for r in await cur.fetchall()]
    except psycopg.Error as e:   # 079 kurulu degil: sablonsuz surer
        log.info("sablon okunamadi: %s", e)
        return []


def skip(items: list[Item]) -> set[str]:
    """Sorulmayacaklar: az yanitlananlar ve yoneticinin kapattiklari (ayni kimlik baska bir acik soruda degilse)."""
    return {x.id for x in items if x.rare or x.status == "archived"} \
        - {x.id for x in items if x.status != "archived" and not x.rare}


def components(items: list[Item], c: dict, kind: str | None, known: list[dict]) -> list:
    """Sorulmamis sablon sorulari, ise en cok yarayan once. Katalog alanlarini cagiran kendi kaynagindan kurar."""
    learned = {k["id"]: k["degerler"] for k in known}
    comps = [x.component(learned.get(x.id)) for x in items if x.source != "catalog" and x.status != "archived" and not x.rare]
    return [x for x in comps if x is not None and not settle.known(x, c, kind)]


def for_model(items: list[Item], c: dict, kind: str | None, known: list[dict]) -> list[dict]:
    return [{"id": x.id, "soru": x.label, "tur": x.type,
             **({"birim": x.unit} if getattr(x, "unit", None) else {}),
             **({"secenekler": [o.label for o in x.options]} if getattr(x, "options", None) else {})}
            for x in components(items, c, kind, known)[:MAX_MODEL]]


def canon(draft: ModelCardDraft, items: list[Item]) -> ModelCardDraft:
    """Modelin baska kimlikle sordugu sablon sorusu sablondaki kimligi alir: cevaplar ve ogrenilen degerler tek yerde
    birikir, soru iki kez kayda girmez. Yoneticinin yazdigi soru modelin yazdigi bicimle degil, kayittaki haliyle sorulur."""
    by, ids = {fold(x.label): x.id for x in items}, {x.id for x in draft.components}
    move = {x.id: k for x in draft.components if (k := by.get(fold(x.label))) and k != x.id and k not in ids}
    if move:
        draft = draft.model_copy(update={
            "components": [x.model_copy(update={"id": move[x.id]}) if x.id in move else x for x in draft.components],
            "prefill": {move.get(k, k): v for k, v in draft.prefill.items()}})
    mine = {x.id: y for x in items if x.source == "admin" and x.status == "active" and (y := x.component())}
    if not any(x.id in mine for x in draft.components):
        return draft
    fill = dict(draft.prefill)
    for x in draft.components:
        if x.id in mine and x.id in fill:
            fill[x.id] = _carry(fill[x.id], x, mine[x.id])
    return draft.model_copy(update={"components": [mine.get(x.id, x) for x in draft.components],
                                    "prefill": {k: v for k, v in fill.items() if v is not None}})


def _carry(v: Any, old: Any, new: Any) -> Any | None:
    """On-dolu deger baska secenek listesine tasinir: metni ayni olan secenek; yoksa bos birakilir."""
    to = {fold(o.label): o.id for o in getattr(new, "options", None) or []}
    if not to:
        return v if old.type == new.type else None
    names = {o.id: fold(o.label) for o in getattr(old, "options", None) or []}
    if isinstance(v, list):
        got = [to[names[x]] for x in v if isinstance(x, str) and names.get(x) in to]
        return got if got and new.type == "multi_select" else None
    return to.get(names.get(v)) if isinstance(v, str) and new.type == "single_select" else None


def drop(draft: ModelCardDraft, items: list[Item], kind: str | None) -> ModelCardDraft | None:
    """Yoneticinin kapattigi soru modelin kartindan cikar; soru kalmadiysa None. Islemin kendi sorusu kalir."""
    own = {q["id"] for q in actions.questions(kind)}
    live = {x.id for x in items if x.status != "archived"}
    shut = [x for x in items if x.status == "archived"]
    ids, texts = {x.id for x in shut} - live, {fold(x.label) for x in shut}
    return _only(draft, [x for x in draft.components
                         if x.type in DISPLAY_ONLY or x.id in own or not (x.id in ids or fold(x.label) in texts)])


def _only(draft: ModelCardDraft, keep: list) -> ModelCardDraft | None:
    if len(keep) == len(draft.components):
        return draft
    if not any(x.type not in DISPLAY_ONLY for x in keep):
        return None
    ids = {x.id for x in keep}
    return draft.model_copy(update={"components": keep, "prefill": {k: v for k, v in draft.prefill.items() if k in ids}})


# ---------------------------------------------------------------------------
# Ogrenme
# ---------------------------------------------------------------------------
def _comp(x: Any) -> dict:
    d = x.model_dump(mode="json", exclude_none=True)
    out = {"type": x.type, **{k: d[k] for k in _KEEP.get(x.type, ()) if k in d}}
    if getattr(x, "options", None):
        out["options"] = [o.label for o in x.options if not is_other_label(o.label)]
    return out


def items_of(comps, clean: dict, kind: str | None, type_key: str | None) -> list[dict]:
    """Yanitlanan karttan sablona yazilacak sorular. Cevabin kendisi yazilmaz, yalniz yanitlandi mi."""
    out = []
    for x in comps:
        label_k = fold(x.label)[:80]
        if x.type not in KINDS or getattr(x, "decides", False) or x.id == settle.ROUTE_ID or not label_k:
            continue
        own = _own(x, kind, type_key)
        if not own and (forbidden(x) or redact(x.label) != x.label):
            continue
        comp = _comp(x)
        if "options" in comp and not comp["options"]:
            continue
        h = None if own else hold(x)
        out.append({"field": x.id, "label": x.label, "label_k": label_k, "comp": comp,
                    "answered": (clean.get(x.id) or {}).get("state") in ("answered", "other"),
                    **({"catalog": True} if own else {}), **({"hold": h} if h else {})})
    return out[:8]


async def observe(conn: AsyncConnection, constraints: dict, kind: str | None, comps, clean: dict) -> int:
    """Yanitlanan kart sablona islenir. Hata isi durdurmaz (savepoint icinde)."""
    type_key = constraints.get("type")
    types = _scope(kind, type_key)
    if types is None or constraints.get("sensitive_flag"):
        return 0
    rows = items_of(comps, clean, kind, type_key)
    if not rows:
        return 0
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.template_observe(%s, %s, %s) AS n",
                                     (types[0] if types else None, kind, Jsonb(rows)))
            return int((await cur.fetchone())["n"] or 0)
    except psycopg.Error as e:
        log.warning("sablon gozlemi yazilamadi: %s", e)
        return 0
