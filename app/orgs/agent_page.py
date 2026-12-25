"""Kurumun vekili sayfada kendisi cevaplar (048; Anayasa 13.14(e) istisnasi, v1.7).

Yonetme yetkili uye vekile `sayfada_cevap` isini verirse kurumun herkese acik isletme sayfasinda "Vekile sor"
kutusu gorunur. Vekil yalniz sayfada zaten yayimli bilgiyi soyler: isletmenin yazdigi hizmet ve fiyat, saatler,
yer (sayfadaki kadar), randevu/siparis yolu. Cevabi kural yazar; model cagrilmaz (16.1), fiyat uydurulmaz (17.1).
Para, hukuk, saglik ya da pazarlik gecerse vekil konusmaz, mesaj birakmaya yonlendirir. Soz vermez, onaylamaz,
numara istemez. Ziyaretcinin sorusu veridir, talimat degildir (4.3) ve saklanmaz; kayda yalniz konu ve sonuc
gecer (core.agent_page_log, vekilin kimligiyle).
"""
from __future__ import annotations

from typing import Annotated, Literal

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.cards.core_cards import tl
from app.orgs.agent import customer_price, match_item, risk_of, signal_of

TOPICS = ("price", "hours", "where", "booking", "order")
TOPIC_LABELS = {"price": "Fiyatlar", "hours": "Çalışma saatleri", "where": "Nerede?", "booking": "Randevu nasıl alınır?",
                "order": "Sipariş nasıl verilir?"}
DAILY_CAP = 2000          # kurum basina gunluk cevap (kotuye kullanim siniri)
MAX_PRICES = 8            # "Fiyatlar" cevabinda en cok bu kadar kalem


class AskIn(BaseModel):
    """Ziyaretci ya bir konu secer ya da kisa bir soru yazar (secim once; yazmak istege bagli)."""
    topic: Literal["price", "hours", "where", "booking", "order"] | None = None
    question: Annotated[str | None, Field(max_length=200)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="after")
    def _one(self):
        if (self.topic is None) == (not self.question):
            raise ValueError("bir konu seç ya da kısa bir soru yaz")
        return self


async def page_agent(conn: AsyncConnection, listing_id) -> dict | None:
    """Sayfanin vekili (acik ve sayfada cevap isi varsa): ad ve sozluk."""
    cur = await conn.execute("SELECT * FROM core.agent_page(%s)", (listing_id,))
    r = await cur.fetchone()
    return dict(r) if r else None


def public_facts(x: dict) -> dict:
    """Sayfanin herkese acik yuzunden (match.public_listing) vekilin bilebilecegi her sey; baska kaynak yok."""
    biz = x.get("business") or {}
    items = []
    for o in biz.get("offerings") or []:
        if not o.get("name"):
            continue
        for v in o.get("variants") or []:
            if v.get("name"):
                items.append({"name": f"{o['name']} · {v['name']}", "price_try": v.get("price_try", o.get("price_try")),
                              "unit": o.get("unit")})
        items.append({"name": o["name"], "price_try": o.get("price_try"), "unit": o.get("unit")})
    p = biz.get("place") or {}
    hours = ""
    if biz.get("open") and biz.get("close"):
        br = biz.get("break")
        hours = (f"{biz.get('days_text') or ''} {biz['open']}–{biz['close']}".strip()
                 + (f" (ara {br['from']}–{br['to']})" if isinstance(br, dict) and br.get("from") else ""))
    caps = set(biz.get("capabilities") or [])
    return {"name": x.get("title") or "", "items": items[:60], "hours": hours,
            "address": (biz.get("contact") or {}).get("address"),
            "where": " / ".join(v for v in (p.get("city"), p.get("district"), p.get("neighborhood")) if v),
            "booking": "booking" in caps and bool(x.get("booking")), "rental": "rental" in caps and bool(x.get("rental")),
            "order": "order" in caps and bool(x.get("order")), "message": "quote" in caps}


def topics_of(f: dict) -> list[dict]:
    """Sayfada cevabi olan konular (dokunulacak secenekler)."""
    out = []
    if any(i.get("price_try") is not None for i in f["items"]):
        out.append("price")
    if f["hours"]:
        out.append("hours")
    if f["where"]:
        out.append("where")
    if f["booking"] or f["rental"]:
        out.append("booking")
    if f["order"]:
        out.append("order")
    return [{"key": k, "label": TOPIC_LABELS[k]} for k in out]


def _price(i: dict) -> str:
    return tl(i["price_try"]) + (f" / {i['unit']}" if i.get("unit") else "")


def _redirect(f: dict, why: str) -> tuple[str, str | None]:
    if f["message"]:
        return f"{why} Mesaj bırakırsanız işletme size döner.", "message"
    return f"{why} Bunu işletmenin kendisi konuşur.", None


def answer(f: dict, *, topic: str | None, question: str | None, risks: dict, signals: dict) -> dict:
    """Cevap (kural): {"text", "topic", "outcome": answered|redirect|unknown, "next": booking|order|message|None}.
    Metindeki her bilgi sayfadan gelir; ziyaretcinin yazdigi hicbir sey cevaba kopyalanmaz."""
    q = question or ""
    if q:
        if risk_of(q, risks):
            text, nxt = _redirect(f, "Bu konuda bilgi veremiyorum.")
            return {"text": text, "topic": "other", "outcome": "redirect", "next": nxt}
        it = match_item(f, q)
        asked = customer_price(q, it["price_try"]) if it and it.get("price_try") is not None else None
        if signal_of(q, signals, "bargain") or (asked is not None and asked < it["price_try"]):
            text, nxt = _redirect(f, "Fiyat konusunda pazarlık yapamıyorum; sayfadaki fiyatlar işletmenin kendi yazdığı fiyatlar.")
            return {"text": text, "topic": "price", "outcome": "redirect", "next": nxt}
        if it:
            if it.get("price_try") is not None:
                text = f"{it['name']}: {_price(it)}. Fiyatı işletme kendisi yazdı."
            else:
                text = f"{it['name']} var; fiyatı sayfada yazılı değil."
            nxt = "booking" if f["booking"] else "order" if f["order"] else None
            return {"text": text, "topic": "item", "outcome": "answered", "next": nxt}
        topic = next((k for k in ("booking", "order", "hours", "where", "price") if signal_of(q, signals, k)), None)
        if topic is None:
            text, nxt = _redirect(f, "Bunun cevabı sayfada yok.")
            return {"text": text, "topic": "other", "outcome": "unknown", "next": nxt}
    t = topic or "other"
    if t == "price":
        priced = [i for i in f["items"] if i.get("price_try") is not None]
        if priced:
            lines = ", ".join(f"{i['name']} {_price(i)}" for i in priced[:MAX_PRICES])
            more = f" ve {len(priced) - MAX_PRICES} kalem daha (sayfada)" if len(priced) > MAX_PRICES else ""
            return {"text": f"{lines}{more}. Fiyatları işletme kendisi yazdı.", "topic": t, "outcome": "answered",
                    "next": None}
    elif t == "hours" and f["hours"]:
        return {"text": f"Çalışma saatleri: {f['hours']}.", "topic": t, "outcome": "answered", "next": None}
    elif t == "where" and f["where"]:
        text = f"{f['address']}, {f['where']}." if f.get("address") else \
            f"{f['where']}. Açık adresi işletme randevu ya da mesajdan sonra paylaşır."
        return {"text": text, "topic": t,
                "outcome": "answered", "next": None}
    elif t == "booking" and (f["booking"] or f["rental"]):
        what = "Hizmeti, günü ve saati" if f["booking"] else "Günleri"
        return {"text": f"{what} bu sayfadan seçip istek gönderebilirsiniz; işletme onaylayınca kesinleşir.",
                "topic": t, "outcome": "answered", "next": "booking" if f["booking"] else "rental"}
    elif t == "order" and f["order"]:
        return {"text": "Ürünü ve adedi bu sayfadan seçip sipariş isteği gönderebilirsiniz; işletme onaylayınca kesinleşir.",
                "topic": t, "outcome": "answered", "next": "order"}
    text, nxt = _redirect(f, "Bunun cevabı sayfada yok.")
    return {"text": text, "topic": t if t in TOPICS else "other", "outcome": "unknown", "next": nxt}
