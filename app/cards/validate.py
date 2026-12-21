"""Kart dogrulama, zarf kurma, yedek kart ve cevap dogrulama (Sozlesmeler 5)."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError

from app.cards.schema import (
    DISPLAY_ONLY,
    CardAnswer,
    CardEnvelope,
    ModelCardDraft,
    Provenance,
)
from app.lexicon import HINTS, lower_tr
from app.places.trades import trade_for


class CardInvalid(Exception):
    """Model kartı geçersiz. Mesaj modele bir kez geri verilir (Sozlesmeler 5.2)."""


class AnswerInvalid(Exception):
    pass


_ID_OK = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _slug(raw: Any, fallback: str, taken: set[str]) -> str:
    from app.places.tr import fold

    k = fold(str(raw or "")).replace(" ", "_")[:40] or fallback
    if not k[0].isalpha():
        k = ("s_" + k)[:40]
    base, n = k, 2
    while k in taken:
        k = f"{base[:36]}_{n}"
        n += 1
    taken.add(k)
    return k


def mend_draft(data: Any) -> Any:
    """Modelin kartindaki bicim hatalarini anlam degistirmeden duzeltir (kart yedek yola dusmesin diye):
    kurala uymayan bilesen / secenek id'si ("KDV_%20", "Hizmet bedeli") addan turetilir, prefill buna gore
    tasinir; serbest metin alani zorunlu yazildiysa istege bagli olur. Icerige (soru, secenek metni) dokunmaz."""
    if not isinstance(data, dict) or not isinstance(data.get("components"), list):
        return data
    data = {**data, "components": [dict(c) if isinstance(c, dict) else c for c in data["components"]]}
    prefill = dict(data["prefill"]) if isinstance(data.get("prefill"), dict) else None
    comp_ids: set[str] = {c["id"] for c in data["components"] if isinstance(c, dict) and _ID_OK.match(str(c.get("id")))}
    for i, c in enumerate(data["components"]):
        if not isinstance(c, dict):
            continue
        cid = c.get("id")
        if not _ID_OK.match(str(cid)):
            c["id"] = _slug(cid or c.get("label"), f"soru_{i + 1}", comp_ids)
            if prefill is not None and isinstance(cid, str) and cid in prefill:
                prefill[c["id"]] = prefill.pop(cid)
        if c.get("type") == "text" and c.get("required") is True:
            c["required"] = False
        if isinstance(c.get("options"), list):
            taken = {o["id"] for o in c["options"] if isinstance(o, dict) and _ID_OK.match(str(o.get("id")))}
            moved: dict[str, str] = {}
            opts = []
            for j, o in enumerate(c["options"]):
                if isinstance(o, dict) and not _ID_OK.match(str(o.get("id"))):
                    o = {**o, "id": _slug(o.get("id") or o.get("label"), f"secenek_{j + 1}", taken)}
                    if isinstance(c["options"][j].get("id"), str):
                        moved[c["options"][j]["id"]] = o["id"]
                opts.append(o)
            c["options"] = opts
            if prefill is not None and moved and c["id"] in prefill:
                v = prefill[c["id"]]
                prefill[c["id"]] = [moved.get(x, x) for x in v] if isinstance(v, list) else moved.get(v, v)
    if prefill is not None:
        data["prefill"] = prefill
    return data


def parse_model_draft(data: Any) -> ModelCardDraft:
    try:
        return ModelCardDraft.model_validate(mend_draft(data))
    except ValidationError as e:
        # Modele geri verilecek kisa, yapilandirilmis hata ozeti
        msgs = [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()[:10]]
        raise CardInvalid("; ".join(msgs)) from e


def build_envelope(
    draft: ModelCardDraft,
    *,
    intent_id: UUID,
    audience: str,
    role_scope: str,
    provenance: Provenance,
    ttl: timedelta,
) -> CardEnvelope:
    return CardEnvelope(
        card_id=uuid4(),
        intent_id=intent_id,
        audience=audience,
        role_scope=role_scope,
        title=draft.title,
        subtitle=draft.subtitle,
        prefill=draft.prefill,
        components=draft.components,
        actions=draft.actions,
        expires_at=datetime.now(timezone.utc) + ttl,
        provenance=provenance,
    )


# Model yokken bile yedek kartin ilk secimi mesajdan kuralla tahmin edilir (yalniz on secim; kullanici degistirir).
# Genel fiiller db/seed/chat_hints.json'dadir; sektor adlari (boya, tesisat, nakliye...) koda ya da o dosyaya
# yazilmaz, katalog turlerinin talep kokleri (words) bulur: yeni tur eklenince tahmin de onu tanir.
def guess_category(text: str) -> str | None:
    t = lower_tr(text)
    hit = next((cid for cid, words in HINTS.guess if any(w in t for w in words)), None)
    if hit or not HINTS.guess_catalog or not t.strip():
        return hit
    return HINTS.guess_catalog if trade_for(text, route=HINTS.guess_catalog) else None


def fallback_draft(text: str = "", more: list[dict] | None = None) -> ModelCardDraft:
    """Yedek kart (model yokken): single_select (niyet kategorisi) + istege bagli text (Sozlesmeler 5.3).
    Mesajdan tahmin edilebiliyorsa kategori on secili gelir. more: islem sozlugunden ek yollar
    ({"id": yol anahtari, "label"}; or. Plan yapmak), ticari olmayan isler de secilebilsin diye."""
    guess = guess_category(text)
    return ModelCardDraft.model_validate(
        {
            "title": "Size nasıl yardımcı olalım?",
            "prefill": {"category": guess} if guess else {},
            "components": [
                {
                    "type": "single_select", "id": "category", "label": "Ne yapmak istiyorsunuz?",
                    "required": True, "allow_other": True, "decides": True,
                    "options": [
                        {"id": "get_service", "label": "Usta / hizmet bulmak"},
                        {"id": "sell", "label": "Bir şey satmak"},
                        {"id": "buy", "label": "Bir şey almak"},
                        {"id": "rent", "label": "Kiralamak"},
                        {"id": "booking", "label": "Randevu / rezervasyon"},
                        *(more or [])[:3],
                    ],
                },
                {"type": "text", "id": "detail", "label": "Eklemek istediğiniz (isteğe bağlı)",
                 "required": False, "max_len": 280},
            ],
            "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
        }
    )


# ---------------------------------------------------------------------------
# Cevap dogrulama: sunucuda, gonderilen kartin semasina gore (Sozlesmeler 5.4)
# ---------------------------------------------------------------------------
def _num(v: Any, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise AnswerInvalid(f"{name}: sayı bekleniyor")
    return float(v)


def _in_bounds(x: float, lo, hi, name: str) -> None:
    if lo is not None and x < lo or hi is not None and x > hi:
        raise AnswerInvalid(f"{name}: sınır dışı")


def _date(v: Any, name: str) -> date:
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        raise AnswerInvalid(f"{name}: tarih (YYYY-AA-GG) bekleniyor")


def validate_answers(card: CardEnvelope, ans: CardAnswer) -> dict[str, dict]:
    if ans.card_id != card.card_id:
        raise AnswerInvalid("kart kimliği uyuşmuyor")
    if card.expires_at < datetime.now(timezone.utc):
        raise AnswerInvalid("kartın süresi doldu")

    out: dict[str, dict] = {}
    for cid in ans.answers:
        c = card.component(cid)
        if c is None or c.type in DISPLAY_ONLY:
            raise AnswerInvalid(f"bilinmeyen alan: {cid}")

    for c in card.components:
        if c.type in DISPLAY_ONLY:
            continue
        a = ans.answers.get(c.id)
        if a is None:
            if c.required and ans.action in ("submit", "confirm"):
                raise AnswerInvalid(f"{c.id}: cevap gerekli")
            continue
        if a.state != "other" and a.other_text:
            raise AnswerInvalid(f"{c.id}: other_text yalnız 'Diğer' seçiminde")
        if a.state == "other" and not getattr(c, "allow_other", True):
            raise AnswerInvalid(f"{c.id}: 'Diğer' kapalı")
        if a.state != "answered" and getattr(c, "require_district", False):
            raise AnswerInvalid(f"{c.id}: il ve ilçe gerekli")
        if a.state in ("unknown", "skipped") and getattr(c, "decides", False):
            raise AnswerInvalid(f"{c.id}: bu soru akışı belirler, bir seçenek seçilmeli")
        if a.state != "answered":
            out[c.id] = {"state": a.state, "value": None, "other_text": a.other_text}
            continue

        v = a.value
        t = c.type
        if t == "single_select":
            if v not in {o.id for o in c.options}:
                raise AnswerInvalid(f"{c.id}: geçersiz seçenek")
        elif t == "multi_select":
            ids = {o.id for o in c.options}
            if not isinstance(v, list) or not v or any(x not in ids for x in v) or len(set(v)) != len(v):
                raise AnswerInvalid(f"{c.id}: geçersiz seçim")
            if c.max_select and len(v) > c.max_select:
                raise AnswerInvalid(f"{c.id}: en çok {c.max_select} seçim")
        elif t == "range":
            if not isinstance(v, dict) or set(v) != {"from", "to"}:
                raise AnswerInvalid(f"{c.id}: {{from,to}} bekleniyor")
            lo, hi = _num(v["from"], c.id), _num(v["to"], c.id)
            if lo > hi:
                raise AnswerInvalid(f"{c.id}: from <= to olmalı")
            _in_bounds(lo, c.min, c.max, c.id)
            _in_bounds(hi, c.min, c.max, c.id)
        elif t == "number":
            _in_bounds(_num(v, c.id), c.min, c.max, c.id)
        elif t == "capacity_picker":
            if not isinstance(v, int) or isinstance(v, bool):
                raise AnswerInvalid(f"{c.id}: tam sayı bekleniyor")
            _in_bounds(v, c.min, c.max, c.id)
        elif t == "date":
            d = _date(v, c.id)
            _in_bounds_d(d, c.min, c.max, c.id)
        elif t == "date_range":
            if not isinstance(v, dict) or set(v) != {"from", "to"}:
                raise AnswerInvalid(f"{c.id}: {{from,to}} bekleniyor")
            d1, d2 = _date(v["from"], c.id), _date(v["to"], c.id)
            if d1 > d2:
                raise AnswerInvalid(f"{c.id}: from <= to olmalı")
            _in_bounds_d(d1, c.min, c.max, c.id)
            _in_bounds_d(d2, c.min, c.max, c.id)
        elif t == "slot_picker":
            ids = {o.id for o in c.slots}
            vals = v if isinstance(v, list) else None
            if not vals or any(x not in ids for x in vals) or (not c.multi and len(vals) != 1):
                raise AnswerInvalid(f"{c.id}: geçersiz zaman dilimi")
        elif t == "location":
            if not isinstance(v, dict) or not isinstance(v.get("area_id"), str) or len(v["area_id"]) > 64:
                raise AnswerInvalid(f"{c.id}: {{area_id, radius}} bekleniyor")
            if not c.radius_options:
                v.pop("radius", None)   # yaricap sorulmadi
            elif v.get("radius") not in c.radius_options:
                raise AnswerInvalid(f"{c.id}: geçersiz yarıçap")
            d = v.get("district")
            if d is not None and (not isinstance(d, str) or len(d) > 80):
                raise AnswerInvalid(f"{c.id}: geçersiz ilçe")
            if isinstance(d, str):
                v["district"] = " ".join(d.split()) or None
            if c.require_district and not v.get("district"):
                raise AnswerInvalid(f"{c.id}: ilçe gerekli")
            n = v.get("neighborhood")
            if n is not None and (not isinstance(n, str) or len(n) > 80 or not v.get("district")):
                raise AnswerInvalid(f"{c.id}: geçersiz mahalle")
            if isinstance(n, str):
                v["neighborhood"] = " ".join(n.split()) or None
                if v["neighborhood"] is None:
                    del v["neighborhood"]
            if set(v) - {"area_id", "radius", "district", "neighborhood"}:
                raise AnswerInvalid(f"{c.id}: bilinmeyen alan")
        elif t == "photo_upload":
            if not isinstance(v, list) or len(v) > c.max_files or not all(
                isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", x) for x in v
            ):
                raise AnswerInvalid(f"{c.id}: geçersiz dosya referansı")
        elif t == "text":
            if not isinstance(v, str) or len(v) > c.max_len:
                raise AnswerInvalid(f"{c.id}: en çok {c.max_len} karakter")
        elif t == "contact_pick":
            raise AnswerInvalid(f"{c.id}: kişiler ayrı uç noktadan gönderilir")
        elif t == "comparison":
            ids = {q.get("id") for q in c.quotes}
            if v not in ids:
                raise AnswerInvalid(f"{c.id}: geçersiz teklif")
        elif t == "confirm":
            if not isinstance(v, bool):
                raise AnswerInvalid(f"{c.id}: true/false bekleniyor")
        out[c.id] = {"state": "answered", "value": v, "other_text": None}
    return out


def _in_bounds_d(d: date, lo, hi, name: str) -> None:
    if lo is not None and d < lo or hi is not None and d > hi:
        raise AnswerInvalid(f"{name}: tarih sınır dışı")
