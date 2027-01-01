"""Is sohbeti: bir isin olaylarindan (core.events) okunur sohbet akisi kurar.

Yalniz okur (L0). Kullanicinin mesajlari ve kart cevaplari "ben", vekilin yanitlari ve sordugu
kartlar "vekil", araclarin yaptigi isler kisa "iz" satiri olur. Model metin uretmez; her satir
kayitli bir olaydan turetilir.
"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from psycopg import AsyncConnection

from app.agent.flow import FlowError
from app.agent.jobs import nice_value
from app.cards.core_cards import tl

# Arac/olay -> iz metni. Listede olmayan ic olaylar sohbete girmez.
TRACE = {
    "contact_pick": "Rehberinden seçtiğin kişileri ekledim",
    "place_pick": "Seçtiğin yerel işletmeleri ekledim",
    "create_quote_request": "Teklif isteğini hazırladım",
    "generate_magic_link": "Teklif bağlantısını hazırladım",
    "build_wa_link": "WhatsApp mesajını hazırladım",
    "compare_quotes": "Teklifleri yan yana koydum",
    "create_hold": "Randevu isteğini gönderdim",
    "create_order": "Sipariş isteğini gönderdim",
    "create_rental": "Kiralama isteğini gönderdim",
}
EVENT_TRACE = {
    "quote_submitted": "Yeni teklif geldi",
    "interest_received": "Biri bu işle ilgilendi",
    "consent_given": "Şartları onayladın",
    "booking_requested": "Randevu isteği geldi",
}
# Teklif toplayan is (140): tutar olayin kendisinde yazar
BID_TRACE = {"bid_received": "Yeni teklif geldi: {}", "bidding_won": "Süre bitti, kazanan teklif: {}"}
SAVE_EDIT = "save_edit"   # edit.SAVE
_STATE = {"skipped": "Geçtim", "unknown": "Bilmiyorum"}
KINDS = ("chat_message", "chat_reply", "card_rendered", "card_answered", "tool_called", *EVENT_TRACE, *BID_TRACE)


def _labels(card: dict) -> dict:
    """Kart bileseni id -> (etiket, secenek id -> etiket)."""
    out = {}
    for c in card.get("components") or []:
        opts = {o.get("id"): o.get("label") for o in (c.get("options") or c.get("slots") or []) if isinstance(o, dict)}
        label = c.get("short") or c.get("label") or ""
        if c.get("type") == "comparison":   # secilen teklif kimligiyle degil, sahibi ve tutariyla okunur
            opts = {q.get("id"): " · ".join(x for x in (q.get("provider"), tl(q["price"]) if q.get("price") else None) if x)
                    for q in c.get("quotes") or []}
            label = "Seçtiğim teklif"
        out[c.get("id")] = (label, opts, c.get("type"), c.get("unit"), c.get("later_label"))
    return out


def _value(v: object, opts: dict, ctype: str | None) -> str:
    if v is None:
        return ""
    if ctype == "confirm":
        return "Onaylıyorum" if v else "Onaylamıyorum"
    if isinstance(v, list):
        return ", ".join(_value(x, opts, None) for x in v if x is not None)
    if isinstance(v, dict):
        parts = [v.get(k) for k in ("il", "ilce", "area_id", "district", "city", "label", "name", "min", "max") if v.get(k)]
        return " ".join(str(p) for p in parts)[:80]
    if isinstance(v, bool):
        return "Evet" if v else "Hayır"
    return str(opts.get(v, v))[:120]


def answer_text(card: dict | None, answers: dict, action: str | None) -> str:
    labels = _labels(card or {})
    parts = []
    for cid, a in (answers or {}).items():
        if not isinstance(a, dict):
            continue
        label, opts, ctype, unit, later = labels.get(cid, ("", {}, None, None, None))
        if a.get("state") == "other":
            val = a.get("other_text") or ""
        elif a.get("state") in _STATE:
            val = later if later and a["state"] == "skipped" else _STATE[a["state"]]
        elif ctype == "number" and a.get("value") is not None:
            val = nice_value(f"{a['value']} {unit or ''}".strip())
        else:
            val = _value(a.get("value"), opts, ctype)
        if val:
            label = label.rstrip("?").rstrip()   # soru etiketi ("Kimlerle?") -> "Kimlerle: ..."
            parts.append(f"{label}: {val}" if label and len(parts) < 6 else val)
    if parts:
        return " · ".join(parts[:6])
    return {"skip": "Bu soruyu geçtim", "cancel": "Vazgeçtim"}.get(action or "", "Tamam")


def _at(ts: datetime) -> str:
    return ts.isoformat()


async def job_timeline(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, limit: int = 120) -> list[dict]:
    cur = await conn.execute(
        "SELECT constraints, created_at FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id)
    )
    intent = await cur.fetchone()  # RLS: baskasinin niyeti gorunmez
    if not intent:
        raise FlowError("iş bulunamadı", 404)
    cur = await conn.execute(
        """SELECT kind, payload, created_at FROM core.events
            WHERE owner_id = %s AND intent_id = %s AND kind = ANY(%s)
            ORDER BY created_at, id LIMIT %s""",
        (owner_id, intent_id, list(KINDS), limit),
    )
    rows = await cur.fetchall()

    out: list[dict] = []
    cards: dict[str, dict] = {}
    cons = intent["constraints"] or {}
    # Sohbeti silinen is (085): konusma yok, adim izleri (teklif geldi, ilgi, baglanti) durur
    first = "" if cons.get("talk_erased_at") else (cons.get("first_message") or "").strip()
    if first and not any(r["kind"] == "chat_message" for r in rows):
        out.append({"who": "me", "text": first, "at": _at(intent["created_at"])})
    last_card_title = None
    for r in rows:
        p, k, at = r["payload"] or {}, r["kind"], _at(r["created_at"])
        if k == "chat_message" and p.get("text"):
            out.append({"who": "me", "text": p["text"], "at": at})
        elif k == "chat_reply" and p.get("text"):
            out.append({"who": "ai", "text": p["text"], "at": at})
        elif k == "card_rendered":
            cards[str(p.get("card_id"))] = p
            if (p.get("actions") or [{}])[0].get("id") == SAVE_EDIT:
                continue   # duzenleme formunu acmak bir sey soylemez; kaydedince cevap ve yanit yazilir
            title = p.get("title")
            if title and title != last_card_title:  # ayni kart yenilenince tekrar yazma
                out.append({"who": "ai", "text": title, "sub": p.get("subtitle"), "card_id": p.get("card_id"), "at": at})
                last_card_title = title
        elif k == "card_answered":
            card = cards.get(str(p.get("card_id")))
            out.append({"who": "me", "text": answer_text(card, p.get("answers") or {}, p.get("action")), "at": at})
            last_card_title = None
        elif k == "tool_called" and p.get("tool") in TRACE:
            text = TRACE[p["tool"]]
            if not (out and out[-1].get("who") == "trace" and out[-1]["text"] == text):
                out.append({"who": "trace", "text": text, "at": at})
        elif k in EVENT_TRACE:
            out.append({"who": "trace", "text": EVENT_TRACE[k], "at": at, "hot": k == "quote_submitted"})
        elif k in BID_TRACE and p.get("amount_try"):
            out.append({"who": "trace", "text": BID_TRACE[k].format(tl(p["amount_try"])), "at": at, "hot": True})
    return out
