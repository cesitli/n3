"""Cekirdegin kendisinin kurdugu kartlar (model degil).

Onay, kisi secimi, saglayici teklif karti ve karsilastirma kartlari eylemin gercek
parametrelerini tasir; bu yuzden modelden degil cekirdekten gelir (Anayasa 5.3).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from app import actions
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
        return getattr(component, "later_label", None) or "Geçildi"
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
        n = int(v) if isinstance(v, float) and v.is_integer() else v
        return f"{n}{' ' + component.unit if component.unit else ''}"
    if t == "location":
        place = f"{v['area_id']} / {v['district']}" if v.get("district") else v["area_id"]
        if v.get("neighborhood"):
            place += f" / {v['neighborhood']}"
        return f"{place} ({v['radius']} km)" if v.get("radius") else place
    if t == "photo_upload":
        return f"{len(v)} fotoğraf"
    return str(v)


SOLO_CONSEQUENCE = ("Onaylarsan belgeyi hazırlarım; kontrol edip kesersin, kesilen belge numaralanır. "
                    "Kimseye bir şey gönderilmez; paylaşmak istersen sen paylaşırsın.")


PAGES_CONSEQUENCE = ("Onaylarsan işine uyan sayfaları gösteririm; birini açıp randevu ister ya da mesaj bırakırsın. "
                     "Kimseye teklif isteği gönderilmez.")


def confirm_card(intent_id: UUID, role_scope: str, summary: list[dict], ttl: timedelta,
                 journey: Journey | None = None, *, solo: bool = False, closed: bool = False) -> CardEnvelope:
    """summary: [{"label":..., "value":..., "shared": bool}]. Metinler cekirdekten (Anayasa 5.3).
    solo: karsi tarafi olmayan is (belge, 061): hicbir bilgi kimseye gitmez, "paylasilir" isareti yok.
    closed: teklif toplanmayan meslek (106): is, sayfalari listeler; hicbir bilgi kimseye gitmez."""
    j = journey or journey_for(None)
    if solo or closed:
        summary = [{**x, "shared": False} for x in summary]
    comps: list[dict] = []
    if j.note:
        comps.append({"type": "info", "id": "note", "label": "Bilgi", "text": j.note})
    comps.append({
        "type": "confirm", "id": "ok", "label": "Bu bilgilerle hazırlayalım mı?" if solo else "Bu bilgilerle bakalım mı?" if closed else j.confirm_label,
        "required": True, "summary_fields": summary,
        # belge isi: katalogdaki eski metin ("ozet belge ... teklif istenmez, ilan acilmaz") yerine cekirdekten
        "consequence": SOLO_CONSEQUENCE if solo else PAGES_CONSEQUENCE if closed else j.consequence,
    })
    return _env(
        intent_id, "requester", role_scope, ttl,
        title="Özet: doğru mu?",
        subtitle="Bu bilgiler yalnız sende kalır; kimseye gönderilmez." if solo or closed
        else "Yalnızca 'paylaşılır' işaretli bilgiler karşı tarafa gider.",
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
                        journey: Journey | None = None, kind: str | None = None) -> CardEnvelope:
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
             "options": actions.when_options(kind)},
        ],
        actions=[{"id": "submit", "kind": "submit", "label": "Teklifi gönder"}],
    )


def _num(v: Any) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def tl(v: Any) -> str:
    n = _num(v)
    if n is None:
        return "tutar yok"
    s = f"{n:,.0f}" if n == int(n) else f"{n:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".") + " TL"


def recommend_quote(quotes: list[dict], *, urgent: bool) -> tuple[list[dict], str | None, str | None]:
    """Vekilin onerisi: acik ve sabit bir kural, model yok (Anayasa 1.1, 17.1).

    Acil iste once en erken baslayan, sonra en dusuk tutar; degilse once en dusuk tutar, sonra en erken.
    Esitlikte dogrulanmis teklif, sonra once gelen. Ucretli one cikarma siralamaya girmez (17.4).
    Gerekce yalniz tekliflerin kendi tutar ve zamanindan kurulur. Doner: (siralanmis teklifler, oneri id, gerekce).
    """
    if not quotes:
        return [], None, None

    def key(q: dict) -> tuple:
        p, w = _num(q.get("price")), actions.when_rank(q.get("when_key"))
        price = (p is None, p or 0.0)
        tail = (not q.get("verified"), q.get("received_at") or "")
        return (w, *price, *tail) if urgent else (*price, w, *tail)

    ranked = sorted(quotes, key=key)
    top = ranked[0]
    if len(ranked) == 1:
        why = f"Şimdilik tek teklif bu: {tl(top.get('price'))}, başlama {str(top.get('when') or '-').lower()}."
        return ranked, str(top["id"]), why
    nxt = ranked[1]
    bits = []
    tp, np_ = _num(top.get("price")), _num(nxt.get("price"))
    tw, nw = actions.when_rank(top.get("when_key")), actions.when_rank(nxt.get("when_key"))
    if urgent and tw < nw:
        bits.append(f"en erken başlayan ({str(top.get('when')).lower()})")
    if tp is not None and (np_ is None or tp < np_):
        bits.append(f"en uygun tutar ({tl(tp)})")
    if not urgent and tw < nw and not bits:
        bits.append(f"aynı tutarda daha erken başlıyor ({str(top.get('when')).lower()})")
    if not bits and top.get("verified") and not nxt.get("verified"):
        bits.append("teklifi doğrulanmış")
    if not bits:
        bits.append("teklifler denk; ilk gelen bu")
    other = f"Sıradaki: {nxt.get('provider') or 'diğer esnaf'}, {tl(np_)}, {str(nxt.get('when') or '-').lower()}."
    why = " ve ".join(bits)
    why = f"{why[0].upper()}{why[1:]}. {other}"
    if urgent:
        why = "İşin acil olduğu için önce başlama zamanına baktım. " + why
    return ranked, str(top["id"]), why[:200]


def comparison_card(intent_id: UUID, role_scope: str, quotes: list[dict], ttl: timedelta, *,
                    urgent: bool = False, steps: bool = True) -> CardEnvelope:
    comps: list[dict] = [
        {"type": "info", "id": "note", "label": "Uyarı",
         "text": "Teklifler doğrulanmamıştır. Kabul etmeden önce esnafın telefonunu doğrulayın. Platform ödeme almaz ve aracılık etmez."},
    ]
    if not quotes:
        comps.append({"type": "info", "id": "empty", "label": "Henüz teklif yok",
                      "text": "Gelen teklifler burada yan yana gösterilecek."})
        return _env(intent_id, "requester", role_scope, ttl, title="Teklifleri karşılaştır", components=comps,
                    actions=[{"id": "submit", "kind": "submit", "label": "Seç"}])
    # Vekil tek bir oneriyle gelir, son soz kullanicida: oneri secili gelir, digerleri "Hepsini goster" altinda.
    # Secim = isin sonucu (030). Dogrulanmamis teklif yalniz uyari acikca onaylanirsa secilir (Anayasa 14.4).
    ranked, rec, why = recommend_quote(quotes, urgent=urgent)
    comps.append({"type": "comparison", "id": "pick", "label": "Önerim", "required": True, "quotes": ranked,
                  "highlight": rec, "reason": why})
    if any(not q.get("verified") for q in quotes):
        comps.append({"type": "confirm", "id": "ack", "label": "Doğrulanmamış teklif", "required": True,
                      "summary_fields": [],
                      "consequence": "Seçtiğim teklif doğrulanmamışsa esnafın kimliğini ve telefonunu kendim doğrularım."})
    who = (ranked[0].get("provider") or "Öneriyle")
    label = f"{who} ile devam"
    return _env(
        intent_id, "requester", role_scope, ttl,
        title="Teklifler geldi" if len(ranked) > 1 else "Teklif geldi",
        subtitle=("Devam dersen seçimin kaydedilir; iş, adımları iki taraf da onaylayınca kapanır." if steps
                  else "Devam dersen sonuç kaydedilir ve iş kapanır.") + " Başkasını seçmek istersen hepsini görebilirsin.",
        components=comps,
        actions=[{"id": "confirm", "kind": "confirm", "label": label if len(label) <= 30 else "Önerilenle devam"}],
    )
