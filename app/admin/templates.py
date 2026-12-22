"""Yonetim › sablonlar (veritabani: 080_template_admin.sql): tur x islem sorularini gor, onayla, duzenle, ekle, kapat.

- Kullanimla olusan sorular (079) "model onerdi" isaretiyle gelir; tutar ve hukuk sorulari yalniz buradan acilir.
- Yoneticinin yazdigi soru modelinkiyle ayni denetimden gecer: kisisel bilgi ve ozel nitelikli konu sorulmaz, bicim izin
  listesindendir (app/agent/templates.py). Tutar ya da hukuk konusu olup olmadigini yine cekirdek isaretler.
- Tur, islem ve soru listesi burada yazmaz; hepsi kayitlardan gelir. Kimin yanitladigi ve cevabin kendisi gelmez.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import actions, catalog
from app.admin import _q, _Reason, roles
from app.agent import settle, templates
from app.agent.flow import FlowError
from app.cards.schema import _check_text, is_other_label
from app.places.tr import fold

PAGE = 20
OPEN_AT = 5             # kullanimla acilma siniri (kural 079 core.template_observe icinde; burada yalniz ekranda yazar)
Show = Literal["waiting", "proposed", "active", "archived", "all"]
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
Line = Annotated[str, Field(min_length=1, max_length=60)]

# Soru bicimlerinin ekrandaki adi ve hangi ayarlarin istendigi (bicimlerin kendisi: templates.KINDS)
_FORMS = {"single_select": ("Tek seçim", ("options",)), "multi_select": ("Çoklu seçim", ("options",)),
          "number": ("Sayı", ("unit", "min", "max")), "range": ("Aralık", ("unit", "min", "max")),
          "date": ("Tarih", ()), "date_range": ("Tarih aralığı", ()), "capacity_picker": ("Kişi sayısı", ("min", "max")),
          "text": ("Kısa yazı", ())}
FORMS = [{"key": k, "label": _FORMS[k][0], "needs": list(_FORMS[k][1])} for k in templates.KINDS]


class QuestionIn(BaseModel):
    """Yoneticinin yazdigi soru."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: Annotated[str, Field(min_length=3, max_length=80)]
    type: Literal[templates.KINDS]
    options: Annotated[list[Line], Field(max_length=10)] = []
    unit: Annotated[str | None, Field(max_length=12)] = None
    min: Annotated[float | None, Field(ge=-1e9, le=1e9, allow_inf_nan=False)] = None
    max: Annotated[float | None, Field(ge=-1e9, le=1e9, allow_inf_nan=False)] = None

    @field_validator("label", "unit")
    @classmethod
    def _txt(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v

    @field_validator("options")
    @classmethod
    def _opts(cls, v: list[str]) -> list[str]:
        out: dict[str, str] = {}
        for x in v:
            _check_text(x)
            if not is_other_label(x):      # "Diger" her secimde kendiliginden vardir
                out.setdefault(fold(x) or x, " ".join(x.split()))
        return list(out.values())


class AddIn(_Reason):
    type_key: Key | None = None
    action: Key
    question: QuestionIn
    reason: Annotated[str | None, Field(max_length=300)] = None


class ChangeIn(_Reason):
    """Onay, kapatma ya da duzenleme. seen: ekranda gorulen surum; bu arada degistiyse karar uygulanmaz."""
    action: Literal["approve", "archive", "edit"]
    seen: datetime
    question: QuestionIn | None = None
    reason: Annotated[str | None, Field(max_length=300)] = None


async def _need(conn: AsyncConnection) -> list[str]:
    rs = await roles(conn)
    if "catalog" not in rs:
        raise FlowError("Şablonları yalnız katalog yetkisi olan yöneticiler görür.", 403)
    return rs


async def waiting(conn: AsyncConnection) -> int:
    """Yalniz yoneticinin acabilecegi (tutar, hukuk, riskli islem) oneri sayisi; 080 yoksa 0."""
    try:
        return int((await _q(conn, "SELECT core.admin_templates_waiting() AS n"))[0]["n"])
    except FlowError:
        return 0


async def overview(conn: AsyncConnection, show: str, q: str | None, offset: int) -> dict:
    rs = await _need(conn)
    rows = await _q(conn, "SELECT * FROM core.admin_templates(%s, %s, %s, %s)", (show, fold(q), offset, PAGE + 1))
    return {"roles": rs, "waiting": await waiting(conn), "forms": FORMS, "open_at": OPEN_AT, "more": len(rows) > PAGE,
            "actions": [{"key": x.key, "label": x.label, "typed": x.typed} for x in actions.current().ordered() if x.route],
            "groups": rows[:PAGE]}


def _shape(comp: dict) -> str:
    """Sorunun okunur bicimi: "Tek seçim: Siyah, Beyaz"."""
    name = _FORMS.get(comp.get("type"), (str(comp.get("type")), ()))[0]
    if comp.get("options"):
        return f"{name}: {', '.join(comp['options'])}"
    lo, hi = (f"{comp[k]:g}" if isinstance(comp.get(k), (int, float)) else "" for k in ("min", "max"))
    span = f"{lo} - {hi}" if lo and hi else f"en az {lo}" if lo else f"en çok {hi}" if hi else ""
    tail = " ".join(x for x in (span, comp.get("unit") or "") if x)
    return f"{name}: {tail}" if tail else name


async def questions(conn: AsyncConnection, type_key: str | None, action: str) -> dict:
    await _need(conn)
    rows = await _q(conn, "SELECT * FROM core.admin_template_questions(%s, %s)", (type_key, action))
    return {"questions": [{**r, "id": str(r["id"]), "shape": _shape(r["comp"]), "seen": r["updated_at"].isoformat(),
                           "updated_at": r["updated_at"].isoformat()} for r in rows]}


async def types(conn: AsyncConnection, q: str) -> dict:
    await _need(conn)
    return {"types": await _q(conn, "SELECT * FROM core.admin_template_types(%s)", (fold(q),))}


def _item(q: QuestionIn) -> dict:
    """Yoneticinin sorusu, modelin sorusuyla ayni kurallardan gecer."""
    needs = _FORMS[q.type][1]
    comp: dict = {"type": q.type}
    if "options" in needs:
        if len(q.options) < 2:
            raise FlowError("Seçim sorusunda en az iki seçenek olmalı.", 422)
        if q.type == "single_select" and len(q.options) > 8:
            raise FlowError("Tek seçimde en çok 8 seçenek olabilir.", 422)
        comp["options"] = q.options
    for k in ("unit", "min", "max"):
        v = getattr(q, k)
        if k in needs and v is not None:
            comp[k] = int(v) if isinstance(v, float) and v.is_integer() else v
    if q.type == "range" and not {"min", "max"} <= comp.keys():
        raise FlowError("Aralık sorusunda en az ve en çok değeri yazmalısın.", 422)
    if None not in (comp.get("min"), comp.get("max")) and comp["min"] >= comp["max"]:
        raise FlowError("En az değer, en çok değerden küçük olmalı.", 422)
    field, label_k = catalog.slug(q.label) or "soru", fold(q.label)[:80]
    if not label_k:
        raise FlowError("Soruyu yazmalısın.", 422)
    x = templates.build(field, q.label, comp)
    if x is None:
        raise FlowError("Bu ayarlarla soru kurulamıyor; değerleri kontrol et.", 422)
    if templates.forbidden(x):
        raise FlowError("Kişisel bilgi ya da sağlık gibi özel konular şablonda sorulamaz.", 422)
    h = templates.hold(x)
    return {"field": field, "label": q.label, "label_k": label_k, "comp": comp, **({"hold": h} if h else {})}


async def add(conn: AsyncConnection, body: AddIn) -> dict:
    await _need(conn)
    a = actions.get(body.action)
    if a is None:
        raise FlowError("Bu işlem bulunamadı.", 404)
    if a.typed and not body.type_key:
        raise FlowError("Bu işlem için önce bir tür seçmelisin.", 422)
    if not a.typed and body.type_key:
        raise FlowError("Bu işlemin soruları türe göre değişmez; türü boş bırak.", 422)
    item = _item(body.question)
    if body.type_key:
        await catalog.fetch(conn, body.type_key)
    own = [(x["id"], x["label"]) for x in actions.questions(body.action)] \
        + [(f.id, f.label) for f in catalog.fields_for(body.type_key)]
    if item["field"] == settle.ROUTE_ID or any(item["field"] == i or item["label_k"] == fold(lb)[:80] for i, lb in own):
        raise FlowError("Bu soru zaten türün ya da işlemin kendi tanımında var.", 409)
    rows = await _q(conn, "SELECT core.admin_template_save(NULL, %s, %s, %s, NULL, %s) AS id",
                    (body.type_key, body.action, Jsonb(item), body.reason))
    return {"ok": True, "id": str(rows[0]["id"])}


async def change(conn: AsyncConnection, question_id: UUID, body: ChangeIn) -> dict:
    await _need(conn)
    if body.action == "edit":
        if body.question is None:
            raise FlowError("Soruyu yazmalısın.", 422)
        await _q(conn, "SELECT core.admin_template_save(%s, NULL, NULL, %s, %s, %s)",
                 (question_id, Jsonb(_item(body.question)), body.seen, body.reason))
        return {"ok": True, "status": "active"}
    rows = await _q(conn, "SELECT core.admin_template_decide(%s, %s, %s, %s) AS st",
                    (question_id, body.action, body.seen, body.reason))
    return {"ok": True, "status": rows[0]["st"]}
