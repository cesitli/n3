"""Internetsiz, kural tabanli saglayici (katman 0). Gelistirme ve testler icin.

API anahtari yokken sistemin uctan uca calismasini saglar. Cikti, gercek modelle
ayni sozlesmeye (JSON) uyar; boylece dogrulama yolu da test edilir.
"""
from __future__ import annotations

import json

from app.llm.base import LLMResult

_RULES = [
    (("planla", "yemeği", "yemegi", "buluş", "toplantı", "takılmak"), "plan_event"),
    (("tamir", "usta", "tesisat", "boya", "elektrik", "montaj", "temizlik", "nakliye", "tadilat"), "get_service"),
    (("sat",), "sell_asset"),
    (("kirala", "kira"), "rent"),
    (("al", "arıyorum", "ariyorum"), "buy"),
]


# Kullanici kendi isini sunuyor mu (gercek modelde anlam; burada yalniz test icin kaba kural)
_OFFER = {"booking": ("randevu ver", "randevu alsın", "randevu alabilsin", "randevu sistemi", "randevularımı"),
          "order": ("sipariş al", "sipariş versin", "sipariş verebilsin", "siparişlerimi"),
          "rental": ("kiraya ver", "kiralıyorum", "kiralayabilsin", "günlük kiral")}
_ASKING = ("kiralamak istiyorum", "kiralık arıyorum", "randevu almak", "randevu alacağım", "randevu istiyorum", "sipariş vermek", "sipariş vereceğim")


def _offer(low: str) -> dict | None:
    if any(a in low for a in _ASKING):
        return None
    caps = [c for c, words in _OFFER.items() if any(w in low for w in words)]
    return {"capabilities": [*caps, "quote"], "items": []} if caps else None


def _manage(low: str, ctx: dict) -> list[dict]:
    """Isletme sahibinin yonetim cumlesi -> eylem (gercek modelde anlam; burada test icin kaba kural)."""
    names = {e.get("eylem") for e in ctx.get("eylemler") or []}
    steps: list[dict] = []
    if "stok" in low or "stoğ" in low:
        item = next((i for i in ctx.get("sunulanlar") or [] if i.lower().split(" · ")[0] in low), None)
        num = next((int(w) for w in low.replace(",", " ").split() if w.isdigit()), None)
        if item:
            steps.append({"action": "order.set_stock", "args": {"item": item, "stock": 0 if "bitti" in low else num}})
    elif any(w in low for w in ("ödedim", "harcadım", "tahsil ettim")) and any(c.isdigit() for c in low):
        num = next((w for w in low.split() if w[:1].isdigit()), None)
        cat = next((c for c in ("kira", "elektrik", "maaş", "doğalgaz") if c in low), None)
        steps.append({"action": "cashbook.add", "args": {"kind": "income" if "tahsil" in low else "expense",
                                                          "amount": num, "category": cat, "date": None, "note": None}})
    elif "paket" in low or "seans" in low or "abonelik" in low:
        who = low.split(" ", 1)[0] if ("kullandı" in low or "geldi" in low) else None
        steps.append({"action": "package.use", "args": {"customer": who, "note": None}} if who
                     else {"action": "package.list", "args": {}})
    elif "iş emri" in low or "açık iş" in low:
        num = next((w.lstrip("#") for w in low.split() if w.lstrip("#").isdigit()), None)
        st = next((v for k, v in (("teslim", "delivered"), ("bitti", "done"), ("başla", "in_progress"), ("iptal", "cancelled"))
                   if k in low), None)
        steps.append({"action": "workorder.status", "args": {"order": num, "status": st}} if num and st
                     else {"action": "workorder.list", "args": {}})
    elif "kazandım" in low or "gelir" in low or "gider" in low:
        steps.append({"action": "cashbook.month", "args": {}})
    elif "sipariş" in low:
        steps.append({"action": "order.requests", "args": {}})
    elif "randevu" in low or "istek" in low or "kiralama" in low:
        steps.append({"action": "booking.requests", "args": {}})
    elif "yorum" in low:
        steps.append({"action": "reviews.list", "args": {}})
    elif "sayfam" in low:
        steps.append({"action": "page.unpublish" if "kapat" in low else "page.status", "args": {}})
    return [x for x in steps if x["action"] in names]


_GREET = ("merhaba", "selam", "günaydın", "iyi akşamlar", "teşekkür", "sağol", "sağ ol", "nasılsın")


def _card() -> dict:
    return {
        "title": "Birkaç kısa soru",
        "components": [
            {"type": "single_select", "id": "urgency", "label": "Ne zaman lazım?", "required": True,
             "options": [{"id": "today", "label": "Bugün"}, {"id": "this_week", "label": "Bu hafta"},
                         {"id": "flexible", "label": "Acelem yok"}]},
            {"type": "location", "id": "area", "label": "Nerede?", "required": True,
             "radius_options": [5, 10, 25]},
            {"type": "text", "id": "note", "label": "Eklemek istediğiniz", "required": False, "max_len": 280},
        ],
        "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
    }


_STOP = {"icin", "için", "randevu", "vereceğim", "verecegim", "istiyorum", "lazım", "lazim", "bir", "benim"}


def _type_build(ctx: dict) -> dict:
    """Kural tabanli tur: ipucu ya da cumlenin ilk anlamli sozcukleri."""
    words = [w.strip(".,!?").removesuffix("m") if i == 1 else w.strip(".,!?")
             for i, w in enumerate((ctx.get("ipucu") or ctx.get("cumle") or "").split())]
    words = [w for w in words if w.lower() not in _STOP][:2]
    label = " ".join(words).capitalize() or "Yeni tür"
    return {"label": label, "parent": None, "words": [label.lower()], "overture": [],
            "offerings": [{"name": f"{label} hizmeti", "minutes": 60}] if ctx.get("isletme") else []}


class FakeProvider:
    name = "fake"
    tier = 0

    async def complete_json(self, system: str, user: str, *, purpose: str) -> LLMResult:
        if purpose == "converse":
            try:
                ctx = json.loads(user.split("\n\nOnceki", 1)[0])
            except ValueError:
                ctx = {"ilk_cumle": user}
            text = (ctx.get("yeni_mesaj") or ctx.get("ilk_cumle") or "").strip()
            low = text.lower()
            if not ctx.get("niyet") and len(low) < 40 and any(g in low for g in _GREET):
                out = {"reply": "Merhaba! Usta bulmak, bir şey satmak ya da almak için tek cümle yazmanız yeterli.",
                       "kind": "smalltalk", "ready": False, "card": None,
                       "suggestions": ["Klimam soğutmuyor", "Arabamı satmak istiyorum", "Ev taşıyacağım"]}
            elif not ctx.get("niyet") and ctx.get("eylemler") and (steps := _manage(low, ctx)):
                out = {"reply": "Hemen bakıyorum.", "kind": "manage", "ready": False, "card": None, "steps": steps}
            elif not ctx.get("niyet") and (offer := _offer(low)):
                out = {"reply": "İşletme sayfanı kuralım.", "kind": "offer_booking", "ready": False, "card": None,
                       "goal_summary": text[:200], "facts": {}, "offer": offer}
            else:
                kind = ctx.get("niyet") if ctx.get("niyet") not in (None, "unknown") else \
                    next((k for words, k in _RULES if any(w in low for w in words)), "get_service")
                done = bool(ctx.get("cevaplar")) and not ctx.get("duzelt")
                card = _card()
                # Sorulari islem sozlugunde olan is (or. plan): siradaki cevaplanmamis soru, ayni id ile
                said = {c.get("id") for c in ctx.get("cevaplar") or []}
                ask = [q for q in (ctx.get("adimlar") or {}).get(kind) or [] if q["id"] not in said]
                if (ctx.get("adimlar") or {}).get(kind):
                    done = not ask and not ctx.get("duzelt")
                    card = {"title": ask[0]["soru"], "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
                            "components": [{"type": "single_select", "id": ask[0]["id"], "label": ask[0]["soru"],
                                            "required": True, "allow_other": True,
                                            "options": [{"id": "a", "label": "Birinci seçenek"},
                                                        {"id": "b", "label": "İkinci seçenek"}]}]} if ask else None
                out = {"reply": "Teşekkürler, özet hazır." if done else "Anladım. Birkaç kısa soru soralım.",
                       "kind": kind, "goal_summary": (ctx.get("ilk_cumle") or text)[:200] or "Yardım talebi",
                       "facts": {}, "ready": done, "card": None if done else card}
                # "X'i satip Y alacagim": iki bagimsiz is (gercek modelde anlam; burada test icin kaba kural)
                if not ctx.get("niyet") and " satıp " in f" {low} ":
                    head, rest = low.split(" satıp ", 1)
                    obj = rest.split()[0] if rest.split() else None
                    out.update(kind="sell_asset", title=f"{head.split()[-1].capitalize()} satmak",
                               object=head.split()[-1], action="satmak",
                               also=[{"kind": "buy", "title": f"{(obj or 'Bir şey').capitalize()} almak",
                                      "object": obj, "action": "almak"}])
        elif purpose == "type_build":
            out = _type_build(json.loads(user))
        elif purpose == "seo_text":
            c = json.loads(user)
            where = c.get("ilce") or c.get("il") or ""
            out = {"title": f"{c['ad']} – {where} {c.get('tur') or ''}".strip()[:60],
                   "description": (f"{where} bölgesinde {', '.join(c.get('sunulanlar') or [])[:80]}. "
                                   + ("Sayfadan " + ", ".join(c.get("yapilabilenler") or []) + "." if c.get("yapilabilenler") else ""))[:155]}
        else:
            out = {}
        return LLMResult(text=json.dumps(out, ensure_ascii=False), provider=self.name, model="rules-v0",
                         input_tokens=0, output_tokens=0, cost_usd=0.0)
