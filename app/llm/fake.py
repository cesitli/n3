"""Internetsiz, kural tabanli saglayici (katman 0). Gelistirme ve testler icin.

API anahtari yokken sistemin uctan uca calismasini saglar. Cikti, gercek modelle
ayni sozlesmeye (JSON) uyar; boylece dogrulama yolu da test edilir.
"""
from __future__ import annotations

import json

from app import actions
from app.llm.base import LLMResult
from app.places.tr import fold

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


# Hicbir kaliba uymayan ihtiyac (gercek modelde anlam; burada test icin kaba kural)
_SOLVE = ("sıkılıyor", "zorbalığa", "taşınıyoruz")


def _steps_plan(ctx: dict) -> dict:
    """Adimli isin plani: sistem yazar, kisi yapar, baskasi (burada bulunabilen) tamamlar."""
    msg, now = (ctx.get("yeni_mesaj") or ""), ctx.get("adimlar") or []
    if not msg:
        return {"reply": "Önce bir liste hazırlıyorum, sonra sıra sende.", "hedef": "İhtiyaç karşılanmış olur",
                "adimlar": [{"no": 1, "ne": "Uygun seçenekleri listele", "nasil": "Duruma göre üç seçenek yazılır.", "kim": "sistem", "once": []},
                            {"no": 2, "ne": "Listeden birini seç", "nasil": "Birlikte bakıp karar verin.", "kim": "kisi", "once": [1]},
                            {"no": 3, "ne": "Dolabı taktır", "nasil": "Usta gelip takar.", "kim": "baskasi", "kime": "Usta", "yol": "get_service",
                             "cumle": "Dolap montajı için usta arıyorum", "once": [2]}]}
    if "hava" in msg:
        return {"reply": "", "baska": True}
    if msg.replace("İ", "i").lower() in ("iptal", "kapat"):
        return {"reply": "Bu işi kapattım.", "vazgec": True}
    if "değil" in msg:
        return {"reply": "Tamam, ona göre yeniledim.", "baslik": "Veteriner kliniği", "hedef": "Klinik açılmış olur",
                "adimlar": [{"no": len(now) + 1, "ne": "Klinik sayfanı aç", "kim": "kisi", "yol": "offer_booking",
                             "cumle": "Veteriner kliniğim için sayfa açmak istiyorum", "once": []}]}
    keep = [{"no": s["no"], "ne": s["ne"], "kim": {"sistem": "sistem", "kisi": "kisi"}.get(s["kim"], "baskasi"), "once": s["once"]}
            for s in now if s["durum"] != "yapilamadi" and "olmadı" not in msg]
    return {"reply": "Adımları yeniledim.", "adimlar": [*keep, {"no": len(now) + 1, "ne": "Başka bir yol dene", "nasil": msg[:80], "kim": "kisi", "once": []}]}


_GREET = ("merhaba", "selam", "günaydın", "iyi akşamlar", "teşekkür", "sağol", "sağ ol", "nasılsın", "naber",
          "nasıl gidiyor", "sadece sohbet")
_NO = ("etmeyelim", "istemiyorum", "vazgeçtim", "boş ver", "boşver", "gerek yok")
_SAD = ("canım sıkkın", "canim sikkin", "moralim bozuk", "üzgünüm", "çok yoruldum", "bunaldım")
# Nesnesi belli ama ne yapilacagi belli olmayan kisa mesaj (gercek modelde anlam; burada test icin kaba kural)
_UNCLEAR = ("casio saat", "eski saatim")
_DECIDE = {"sell": "sell_asset", "buy": "buy", "fix": "get_service",
           "satmak": "sell_asset", "almak": "buy", "tamir ettirmek": "get_service"}


def _question(text: str) -> tuple[list[dict]] | None:
    """Soru cumlesi -> okunacak kaynaklar (gercek modelde anlam; burada test icin kaba kural)."""
    low = text.lower()
    if "ücretli mi" in low or "neler yapabiliyorsun" in low:
        return ([{"kaynak": "platform"}],)
    if "teklif geldi mi" in low or low.strip() == "hakkımda":
        return ([{"kaynak": "kayitlarim"}],)
    if low.rstrip(" ?").endswith((" var mı", " kim var")):
        return ([{"kaynak": "arama", "ne": text.rstrip(" ?").removesuffix(" var mı").removesuffix(" kim var")}],)
    if low.startswith(("neden ", "nasıl ", "arasındaki fark")) and low.endswith("?") and "nasılsın" not in low:
        return ([],)
    return None


def _decide_card(obj: str) -> dict:
    return {"title": f"{obj.capitalize()} için ne yapmak istiyorsun?",
            "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
            "components": [{"type": "single_select", "id": "eylem", "label": "Ne yapmak istiyorsun?",
                            "required": True, "allow_other": False,
                            "options": [{"id": "sell", "label": "Satmak"}, {"id": "buy", "label": "Almak"},
                                        {"id": "fix", "label": "Tamir ettirmek"},
                                        {"id": "other", "label": "Başka bir şey"}]}]}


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
    near = ctx.get("adaylar") or []   # isletme sayfasi: katalogdaki en yakin aday (yoksa yeni tur)
    if near:
        label = near[0]["label"]
    return {"existing": near[0]["key"] if near else None, "label": label, "parent": None, "words": [label.lower()], "overture": [],
            "offerings": [{"name": f"{label} hizmeti", "minutes": 60}] if ctx.get("isletme") else [],
            "fields": [{"id": "marka", "label": "Marka", "type": "text"},
                       {"id": "durum", "label": "Durumu", "type": "choice", "options": ["Sıfır", "İkinci el"]}]
            if ctx.get("kalem") else [], "goods": bool(ctx.get("kalem"))}


class FakeProvider:
    name = "fake"
    tier = 0

    async def complete_json(self, system: str, user: str, *, purpose: str, **_: object) -> LLMResult:
        if purpose == "converse":
            try:
                ctx = json.loads(user.split("\n\nOnceki", 1)[0])
            except ValueError:
                ctx = {"ilk_cumle": user}
            text = (ctx.get("yeni_mesaj") or ctx.get("ilk_cumle") or "").strip()
            low = text.lower()
            prior = " ".join(x.get("metin", "") if isinstance(x, dict) else str(x) for x in ctx.get("onceki_sohbet") or []
                             if not isinstance(x, dict) or x.get("kim") == "kullanici").lower()
            picked = next((_DECIDE.get(str(c.get("cevap")).lower()) for c in ctx.get("cevaplar") or []
                           if c.get("id") == "eylem"), None)
            if not ctx.get("niyet") and low.startswith("evet") and prior:
                # 2. kademe: niyet onceki sohbetle dogdu ("evet, bir is acalim")
                low = prior
                text = prior
            jobs = ctx.get("acik_isler") or []
            other = next((k for words, k in _RULES if any(w in low for w in words)), None)
            if ctx.get("niyet") not in (None, "unknown") and ctx.get("yeni_mesaj") and low.startswith("bir de ") and other:
                # suren isten baska bir islem basliyor (gercek modelde anlam; burada "bir de ..." kurali)
                rest = text[len("bir de "):].strip(" .!?")
                out = {"reply": "Onu ayrı bir işlem olarak başlattım; bu iş olduğu gibi duruyor.", "kind": ctx["niyet"],
                       "ready": False, "card": None, "also": [{"kind": other, "title": (rest[:1].upper() + rest[1:])[:60]}]}
            elif (ctx.get("yeni_mesaj") or not ctx.get("niyet")) and len(low) < 40 and any(w in low for w in _NO):
                # vazgecme: is acilmaz, ayni isle ilgili soru sorulmaz
                out = {"reply": "Tamam, açmıyorum.", "kind": "smalltalk", "ready": False, "card": None,
                       "vazgec": True, "suggestions": []}
            elif want := _question(text):
                # soru: is acilmaz; kaynagi varsa cekirdek okur, yoksa dogrudan cevaplanir
                out = {"reply": "Bakıyorum." if want[0] else f"Kısa cevap: {text}", "kind": "answer", "ready": False, "card": None,
                       "oku": want[0], "suggestions": ["Biraz daha anlat"]}
            elif not ctx.get("niyet") and any(w in low for w in ("görmek", "nereden", "nerede")) and \
                    (go := next((g["key"] for g in ctx.get("gidilecekler") or []
                                 if g["ad"].lower()[:max(4, len(g["ad"]) - 2)] in low), None)):
                # gezinme: kullanici bir yerini gormek istiyor
                out = {"reply": "İşte burada.", "kind": "smalltalk", "ready": False, "card": None, "git": go}
            elif not ctx.get("niyet") and jobs and "düzenle" in low:
                out = {"reply": "Açıyorum.", "kind": "smalltalk", "ready": False, "card": None, "duzenle": True,
                       "devam": next((j["no"] for j in jobs if j.get("bu_sayfa")), 1)}
            elif not ctx.get("niyet") and jobs and "devam" in low:
                out = {"reply": "Hemen açıyorum.", "kind": "smalltalk", "ready": False, "card": None, "devam": 1}
            elif not ctx.get("niyet") and any(w in low for w in _SAD):
                # duygusunu paylasiyor: is onerisi yok, sicak karsilik ve nazik bir soru (gercek modelde dogal)
                seen = len(ctx.get("onceki_sohbet") or [])
                out = {"reply": "Bunu duyduğuma üzüldüm. Neler oluyor, anlatmak ister misin?" if not seen
                       else "Anlıyorum, bazen her şey üst üste geliyor. Seni en çok ne yoruyor?",
                       "kind": "smalltalk", "ready": False, "card": None, "care": True, "suggestions": []}
            elif not ctx.get("niyet") and len(low) < 40 and any(g in low for g in _GREET):
                hi = "Selam" if "selam" in low else "Merhaba"
                out = {"reply": f"{hi}! “{jobs[0]['baslik']}” işin seni bekliyor." if jobs and not prior
                       else f"{hi}! Hoş geldin, bugün ne yapalım?",
                       "kind": "smalltalk", "ready": False, "card": None, "suggestions": []}
                if ctx.get("kapi_arala") and prior:
                    # sohbet uzadi ve konusulanda bir is var: teklifi model kendi cumlesiyle yapar
                    from app.agent.chitchat import DOOR, DOOR_CHIPS
                    out.update(reply=f"Anladım. {DOOR}", suggestions=list(DOOR_CHIPS))
            elif not ctx.get("niyet") and ctx.get("eylemler") and (steps := _manage(low, ctx)):
                out = {"reply": "Hemen bakıyorum.", "kind": "manage", "ready": False, "card": None, "steps": steps}
            elif not ctx.get("niyet") and low.strip(" .!?") in _UNCLEAR:
                out = {"reply": "Saatin için ne yapmak istiyorsun?", "kind": "unclear", "goal_summary": text[:200],
                       "facts": {}, "ready": False, "object": low.strip(" .!?"), "card": _decide_card(low.strip(" .!?"))}
            elif ctx.get("niyet") == "unknown" and not picked and not ctx.get("cevaplar") \
                    and (ctx.get("ilk_cumle") or "").lower().strip(" .!?") in _UNCLEAR:
                out = {"reply": "Ne yapmak istediğini seç.", "kind": "unclear", "goal_summary": text[:200],
                       "facts": {}, "ready": False, "card": _decide_card((ctx.get("ilk_cumle") or "").lower())}
            elif any(w in (ctx.get("ilk_cumle") or text).lower() for w in _SOLVE) and ctx.get("niyet") in (None, "unknown", "solve"):
                out = {"reply": "Anladım, birlikte çözelim.", "kind": "solve", "goal_summary": (ctx.get("ilk_cumle") or text)[:200], "title": "Birlikte çözelim",
                       "facts": {}, "ready": True, "card": None}
            elif not ctx.get("niyet") and (offer := _offer(low)):
                out = {"reply": "Anladım, randevu ve istek alabileceğin işletme sayfanı kuralım.", "kind": "offer_booking", "ready": False, "card": None,
                       "goal_summary": text[:200], "facts": {}, "offer": offer}
            else:
                kind = ctx.get("niyet") if ctx.get("niyet") not in (None, "unknown") else picked or \
                    next((k for words, k in _RULES if any(w in low for w in words)), "get_service")
                done = bool(ctx.get("cevaplar")) and not ctx.get("duzelt")
                card = _card()
                # Sorulari islem sozlugunde olan is (or. plan): siradaki cevaplanmamis soru, ayni id ile
                said = {c.get("id") for c in ctx.get("cevaplar") or []}
                steps = (ctx.get("adimlar") or {}).get(kind) or []
                if actions.is_listing(kind):
                    steps = []   # satan taraf: tutari ve kalan alanlari ozetten once cekirdek sorar (listing_card)
                ask = [q for q in steps if q["id"] not in said]
                if steps:
                    done = not ask and not ctx.get("duzelt")
                    # Mekan / secenekler: birden cok secilebilir (katilimcilar oylar)
                    comp = {"type": "multi_select", "id": ask[0]["id"], "label": ask[0]["soru"], "required": True,
                            "max_select": 4, "options": [{"id": "a", "label": "Restoran"}, {"id": "b", "label": "Kafe"},
                                                         {"id": "c", "label": "Ev"}]} \
                        if ask and ask[0]["id"] == "place" else \
                        {"type": "single_select", "id": ask[0]["id"], "label": ask[0]["soru"],
                         "required": True, "allow_other": True,
                         "options": [{"id": "a", "label": "Birinci seçenek"}, {"id": "b", "label": "İkinci seçenek"}]} \
                        if ask else None
                    card = {"title": ask[0]["soru"], "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
                            "components": [comp]} if ask else None
                out = {"reply": "Teşekkürler, özet hazır." if done else "Anladım. Birkaç kısa soru soralım.",
                       "kind": kind, "goal_summary": (ctx.get("ilk_cumle") or text)[:200] or "Yardım talebi",
                       "facts": {}, "ready": done, "card": None if done else card}
                if prior and text == prior:
                    out["title"] = text[:60]
                # "X'i satip Y alacagim": iki bagimsiz is (gercek modelde anlam; burada test icin kaba kural)
                if not ctx.get("niyet") and " satıp " in f" {low} ":
                    head, rest = low.split(" satıp ", 1)
                    obj = rest.split()[0] if rest.split() else None
                    out.update(kind="sell_asset", title=f"{head.split()[-1].capitalize()} satmak",
                               object=head.split()[-1], action="satmak",
                               also=[{"kind": "buy", "title": f"{(obj or 'Bir şey').capitalize()} almak",
                                      "object": obj, "action": "almak"}])
        elif purpose == "answer":
            # Okunanin ilk satirlari (gercek modelde soruya gore yazilmis cevap)
            read = json.loads(user.split("\n\nOnceki", 1)[0])["okunan"]
            out = {"reply": " ".join(str(r.get("metin") or json.dumps(r, ensure_ascii=False)) for r in read)[:600] or "Bilgi yok.",
                   "suggestions": ["Biraz daha anlat"]}
        elif purpose == "gap_fix":
            # Isareti ayni olanlar bir grup; ayni adli eski gruba eklenir (gercek modelde anlam)
            c = json.loads(user)
            by: dict[str, list] = {}
            for g in c["eksikler"]:
                by.setdefault(g["isaret"], []).append(g)
            out = {"gruplar": [{"no": next((x["no"] for x in c["gruplar"] if x["baslik"] == xs[0]["ad"]), None), "baslik": xs[0]["ad"], "neden": "Bu iş için bağlantı yok.",
                                "cozum": "Bağlantı kurulur, kişi buradan bitirir.", "yol": "build", "eksikler": [x["no"] for x in xs]} for xs in by.values()]}
        elif purpose == "steps_plan":
            out = _steps_plan(json.loads(user.split("\n\nOnceki", 1)[0]))
        elif purpose == "step_do":
            out = {"sonuc": "Seçenekler\n- Bahçe işleri\n- Ahşap boyama\n- Balık tutma"}
        elif purpose == "type_build":
            out = _type_build(json.loads(user))
        elif purpose == "listing_text":
            # Kaynagiyla tek cumle: "Satılık daire, Oda sayısı 3+1." (gercek modelde dogal cumleler)
            c = json.loads(user)
            fs = [f for f in c.get("bilgiler") or [] if f["id"] != "baslik"][:3]
            out = {"cumleler": [{"metin": f"{c.get('baslik') or 'İlan'}: " + ", ".join(f"{f['soru'].rstrip('?')} {f['cevap']}" for f in fs) + ".",
                                 "kaynak": [f["id"] for f in fs]}] if fs else [],
                   "sor": [x["id"] for x in c.get("eksikler") or []][:2]}
        elif purpose == "catalog_types":
            # Adinda ayni sozcuk gecen tur: "Mutfak > Termos" -> "Mutfak ürünleri" (gercek modelde anlam)
            c = json.loads(user)
            cut = lambda s: {w[:5] for w in fold(s.split(": ", 1)[-1]).split() if len(w) > 3 and not w.startswith("urun")}  # noqa: E731
            kinds = [cut(t.split(" (")[0]) for t in c["turler"]]
            out = {"esleme": {str(n): c["turler"][max(range(len(kinds)), key=lambda i: len(kinds[i] & cut(k)) / (len(kinds[i]) or 1))] for n, k in enumerate(c["kategoriler"])}}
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
