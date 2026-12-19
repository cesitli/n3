"""Cekirdegin kendisinin kurdugu kartlar (model degil).

Onay, kisi secimi, saglayici teklif karti ve karsilastirma kartlari eylemin gercek
parametrelerini tasir; bu yuzden modelden degil cekirdekten gelir (Anayasa 5.3).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from app.agent.journeys import Journey, journey_for
from app.cards.schema import CardEnvelope, Provenance

CORE = Provenance(source="core")
LOCATION_ID = "konum"  # cekirdegin il/ilce sorusu (yerel hizmet)


def _env(intent_id: UUID, audience: str, role_scope: str, ttl: timedelta, **body: Any) -> CardEnvelope:
    return CardEnvelope.model_validate(
        {
            "card_id": uuid4(),
            "intent_id": intent_id,
            "audience": audience,
            "role_scope": role_scope,
            "expires_at": datetime.now(timezone.utc) + ttl,
            "provenance": CORE.model_dump(),
            **body,
        }
    )


def describe_answer(component, ans: dict) -> str:
    """Cevabi insan okunur metne cevirir (ozet ve saglayici karti icin)."""
    state = ans.get("state")
    if state == "unknown":
        return "Bilmiyorum"
    if state == "skipped":
        return "Geçildi"
    if state == "other":
        return f"Diğer: {ans.get('other_text') or '-'}"
    v = ans.get("value")
    t = component.type
    if t == "single_select":
        return next((o.label for o in component.options if o.id == v), str(v))
    if t == "multi_select":
        labels = {o.id: o.label for o in component.options}
        return ", ".join(labels.get(x, x) for x in v)
    if t in ("range", "date_range"):
        unit = f" {component.unit}" if getattr(component, "unit", None) else ""
        if v["from"] == v["to"]:  # "2007 - 2007 yil" yerine "2007 yil"
            return f"{v['from']}{unit}"
        return f"{v['from']} - {v['to']}{unit}"
    if t == "number":
        return f"{v}{' ' + component.unit if component.unit else ''}"
    if t == "location":
        place = f"{v['area_id']} / {v['district']}" if v.get("district") else v["area_id"]
        if v.get("neighborhood"):
            place += f" / {v['neighborhood']}"
        return f"{place} ({v['radius']} km)"
    if t == "photo_upload":
        return f"{len(v)} fotoğraf"
    return str(v)


def confirm_card(intent_id: UUID, role_scope: str, summary: list[dict], ttl: timedelta,
                 journey: Journey | None = None) -> CardEnvelope:
    """summary: [{"label":..., "value":..., "shared": bool}]. Metinler cekirdekten (Anayasa 5.3)."""
    j = journey or journey_for(None)
    comps: list[dict] = []
    if j.note:
        comps.append({"type": "info", "id": "note", "label": "Bilgi", "text": j.note})
    comps.append({
        "type": "confirm", "id": "ok", "label": j.confirm_label,
        "required": True, "summary_fields": summary, "consequence": j.consequence,
    })
    return _env(
        intent_id, "requester", role_scope, ttl,
        title="Özet: doğru mu?",
        subtitle="Yalnızca 'paylaşılır' işaretli bilgiler karşı tarafa gider.",
        components=comps,
        actions=[
            {"id": "confirm", "kind": "confirm", "label": "Onayla"},
            {"id": "back", "kind": "back", "label": "Düzelt"},
        ],
    )


def location_card(intent_id: UUID, role_scope: str, ttl: timedelta, prefill: dict | None = None) -> CardEnvelope:
    """Yerel hizmette ozetten once il + ilce (cekirdek karti): konum olmadan uygun usta bulunamaz,
    baglantiyi acan usta da fiyat veremez."""
    return _env(
        intent_id, "requester", role_scope, ttl,
        title="İş nerede?",
        subtitle="İl ve ilçe yeter; açık adres sorulmaz.",
        prefill={LOCATION_ID: prefill} if prefill else {},
        components=[{"type": "location", "id": LOCATION_ID, "label": "İl ve ilçe", "required": True,
                     "require_district": True, "radius_options": [5, 10, 20, 50]}],
        actions=[{"id": "next", "kind": "submit", "label": "Devam"}],
    )


def contact_pick_card(intent_id: UUID, role_scope: str, ttl: timedelta,
                      journey: Journey | None = None) -> CardEnvelope:
    j = journey or journey_for(None)
    return _env(
        intent_id, "requester", role_scope, ttl,
        title=j.pick_title,
        subtitle="İstersen tanıdıklarına da sorabilirsin: rehberinden tek tek seç. Rehberin toplu okunmaz.",
        components=[
            {"type": "contact_pick", "id": "contacts", "label": "Rehberden kişi (isteğe bağlı)", "required": False,
             "max_contacts": 5, "purpose": j.pick_purpose},
        ],
        actions=[{"id": "submit", "kind": "submit", "label": "Seçtiklerime bağlantı hazırla"}],
    )


def provider_quote_card(intent_id: UUID, shared_text: str, ttl: timedelta,
                        journey: Journey | None = None) -> CardEnvelope:
    """Magic link ile acilan saglayici karti: en cok 3 bilesen (Sozlesmeler 4)."""
    j = journey or journey_for(None)
    return _env(
        intent_id, "provider", "provider", ttl,
        title="Teklif isteği",
        subtitle=j.provider_subtitle,
        components=[
            {"type": "info", "id": "job", "label": "İş", "text": shared_text[:280]},
            {"type": "number", "id": "price", "label": j.price_label, "required": True,
             "min": 0, "max": 100_000_000, "unit": "TL"},
            {"type": "single_select", "id": "when", "label": j.when_label,
             "required": True, "allow_other": False,
             "options": [
                 {"id": "today", "label": "Bugün"},
                 {"id": "this_week", "label": "Bu hafta"},
                 {"id": "next_week", "label": "Gelecek hafta"},
                 {"id": "later", "label": "Daha sonra"},
             ]},
        ],
        actions=[{"id": "submit", "kind": "submit", "label": "Teklifi gönder"}],
    )


def comparison_card(intent_id: UUID, role_scope: str, quotes: list[dict], ttl: timedelta) -> CardEnvelope:
    comps: list[dict] = [
        {"type": "info", "id": "note", "label": "Uyarı",
         "text": "Teklifler doğrulanmamıştır. Kabul etmeden önce esnafın telefonunu doğrulayın. Platform ödeme almaz ve aracılık etmez."},
    ]
    if not quotes:
        comps.append({"type": "info", "id": "empty", "label": "Henüz teklif yok",
                      "text": "Gelen teklifler burada yan yana gösterilecek."})
        return _env(intent_id, "requester", role_scope, ttl, title="Teklifleri karşılaştır", components=comps,
                    actions=[{"id": "submit", "kind": "submit", "label": "Seç"}])
    # Secim = isin sonucu (030). Dogrulanmamis teklif yalniz uyari acikca onaylanirsa secilir (Anayasa 14.4).
    comps.append({"type": "comparison", "id": "pick", "label": "Gelen teklifler", "required": True, "quotes": quotes})
    if any(not q.get("verified") for q in quotes):
        comps.append({"type": "confirm", "id": "ack", "label": "Doğrulanmamış teklif", "required": True,
                      "summary_fields": [],
                      "consequence": "Seçtiğim teklif doğrulanmamışsa esnafın kimliğini ve telefonunu kendim doğrularım."})
    return _env(
        intent_id, "requester", role_scope, ttl,
        title="Teklifleri karşılaştır",
        subtitle="Birini seçersen sonuç kaydedilir ve iş kapanır.",
        components=comps,
        actions=[{"id": "confirm", "kind": "confirm", "label": "Bu teklifi seç"}],
    )
