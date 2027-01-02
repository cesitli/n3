"""Sonuc: her is bir sonucla kapanir (cekirdek denklem: ... x Islem = Sonuc; migration 030).

Sonuc turleri veridedir (sahipsiz `outcome` dugumleri); kodda sonuc listesi yoktur. Isi kapatan tek yol
`core.close_intent`: sonuc turu, secilen teklif ve dogrulanmamis teklif uyarisi orada denetlenir; teklifin
esnafi ve tutari olay kaydindan okunur, istemciden alinmaz. Model sonuc yazamaz; yalniz kullanicinin kart
cevabi yazar.

Iki kart:
- Karsilastirma karti ("X ile devam"): teklif secimi = `needs: quote` olan sonuc. Isleminde `after` adimlari
  olan iste (035) secim isi kapatmaz: eslesme baslar, adimlar iki tarafin onayiyla ilerler ve son adimla
  ayni sonuc iki tarafin onayi olarak yazilir (match_select, step_confirm).
- "Bu is ne oldu?" karti: sozlukteki sonuclar (teklif yoksa teklif isteyenler gizlenir).

030 yuklenmemisse kapatma eski yoldan (cancelled, sonucsuz) yurur; akis bozulmaz.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions
from app.cards import core_cards
from app.cards.schema import CardEnvelope
from app.config import get_settings

GAVE_UP = "gave_up"
MATCH_LINK_TTL = timedelta(days=30)  # esnafin adim baglantisi (035)  # "Bu isi kapat" dugmesinin sonucu (sozlukte tanimli olmali)


class OutcomeError(Exception):
    def __init__(self, msg: str, status: int = 422):
        super().__init__(msg)
        self.status = status


async def available(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT to_regprocedure('core.close_intent(uuid,text,jsonb)') IS NOT NULL AS ok")
    row = await cur.fetchone()
    return bool(row and row["ok"])


async def outcome_types(conn: AsyncConnection, kind: str | None = None) -> list[dict]:
    """Etkin sonuc turleri, sozluk sirasiyla. kind verilirse yalniz o islemin izin verdikleri (031) ve
    iptal turundekiler (Vazgectim her iste gecerli); veritabanindaki bekci de ayni kurala bakar."""
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, attributes ->> 'needs' AS needs,
                  attributes ->> 'state' AS state,
                  coalesce((attributes ->> 'matched')::boolean, false) AS matched,
                  coalesce((attributes ->> 'on_platform')::boolean, false) AS on_platform
             FROM core.nodes
            WHERE owner_id IS NULL AND kind = 'outcome' AND status = 'active' AND attributes ->> 'by' IS DISTINCT FROM 'system'
            ORDER BY (attributes ->> 'order')::numeric NULLS LAST, name""")
    rows = list(await cur.fetchall())
    allowed = actions.outcomes_for(kind) if kind else None
    if (a := actions.get(kind)) and a.result:      # islemin kendi sonucu (108, 109): platformdaki basarili kapanis bu adla gorunur
        for r in rows:
            if r["state"] == "closed" and r["on_platform"]:
                r["label"] = a.result
    return [r for r in rows if allowed is None or r["key"] in allowed or r["state"] == "cancelled"]


_MESSAGES = {
    "is zaten kapanmis": ("Bu iş zaten kapanmış.", 409),
    "is bulunamadi": ("İş bulunamadı.", 404),
    "sonuc: teklif secilmeli": ("Bir teklif seç.", 422),
    "sonuc: teklif bu ise ait degil": ("Bu teklif bu işe ait değil.", 422),
    "sonuc: bu islemde secilemez": ("Bu sonuç bu iş için seçilemez.", 422),
    "sonuc: dogrulanmamis teklif icin uyari onayi gerekli":
        ("Teklif doğrulanmamış: seçmeden önce uyarıyı onayla.", 422),
    "eslesme: zaten var": ("Bu iş için zaten bir teklifle devam ediyorsun.", 409),
    "ucret: once ayrilir": ("Önce konuşmadan işlem ücretini ayır, sonra onayla.", 402),
    "eslesme: bu islemde adim yok": ("Bu iş için eşleşme adımı tanımlı değil.", 409),
    "adim: is bu asamada degil": ("Bu iş şu an bu adımda değil.", 409),
    "adim: sirasi degil": ("Önce önceki adım tamamlanmalı.", 409),
    "adim: bu taraf onaylamaz": ("Bu adımı karşı taraf onaylar.", 403),
    "adim: onaylanan eslesme reddedilemez": ("Onaylanan eşleşme artık reddedilemez.", 409),
}


async def close_intent(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, outcome: str, *,
                       quote_event_id: str | None = None, ack_unverified: bool = False) -> dict:
    """Isi sonucla kapatir (geri alinamaz; veri silinmez). Donus: yazilan sonuc."""
    from app import supply  # dongusel ice aktarmayi onler

    detail: dict[str, Any] = {}
    if quote_event_id:
        detail["quote_event_id"] = str(quote_event_id)
    if ack_unverified:
        detail["ack_unverified"] = True
    try:
        async with conn.transaction():  # hata olursa yalniz bu adim geri alinir (savepoint)
            if await supply.installed(conn):      # dosyayi okuyan isci once katalogu, sonra isi kilitler: ayni sira, yoksa ikisi birbirini bekler
                await conn.execute("SELECT 1 FROM core.supply_feeds WHERE intent_id = %s AND owner_id = %s FOR UPDATE", (intent_id, owner_id))
            cur = await conn.execute("SELECT core.close_intent(%s, %s, %s) AS r",
                                     (intent_id, outcome, Jsonb(detail)))
            row = await cur.fetchone()
    except (errors.RaiseException, errors.NoDataFound, errors.ObjectNotInPrerequisiteState,
            errors.InvalidParameterValue) as e:
        msg = (e.diag.message_primary or "").strip()
        text, status = _MESSAGES.get(msg, ("Sonuç kaydedilemedi.", 422))
        if msg.startswith("sonuc turu bilinmiyor"):
            text = "Bu sonuç seçilemez."
        raise OutcomeError(text, status) from e
    from app.agent.match import archive_for_intent  # dongusel ice aktarmayi onler
    await archive_for_intent(conn, owner_id, intent_id)
    # Islemin kendi sonuc adini yazan tetikleyici (108) kayittadir: kullaniciya donen de o addir
    now = await (await conn.execute("SELECT result FROM core.intents WHERE id = %s", (intent_id,))).fetchone()
    return (now or {}).get("result") or row["r"]


async def _sql(conn: AsyncConnection, q: str, args: tuple) -> dict | None:
    try:
        async with conn.transaction():
            cur = await conn.execute(q, args)
            return await cur.fetchone()
    except (errors.RaiseException, errors.NoDataFound, errors.ObjectNotInPrerequisiteState,
            errors.InvalidParameterValue, errors.InsufficientPrivilege) as e:
        msg = (e.diag.message_primary or "").strip()
        text, status = _MESSAGES.get(msg, ("İşlem yapılamadı.", 422))
        raise OutcomeError(text, status) from e


def _match_link() -> tuple[str, bytes, timedelta]:
    """Esnafin adim baglantisi: token yalniz bir kez kullaniciya doner, ozeti saklanir."""
    token = secrets.token_urlsafe(32)
    url = f"{get_settings().public_base_url.rstrip('/')}/q/{token}"
    return url, hashlib.sha256(token.encode()).digest(), MATCH_LINK_TTL


def wa_share(provider: str | None, url: str) -> str:
    """Numarasiz wa.me: kisiyi kullanici WhatsApp'ta kendisi secer ve gonderir (L3 kullanici eylemi)."""
    who = f"Merhaba {provider}, " if provider else "Merhaba, "
    msg = (f"{who}cesitliilanlar.com üzerinden verdiğin teklifle devam etmek istiyorum. "
           f"Onaylamak ve işin adımlarını görmek için: {url}")
    return "https://wa.me/?text=" + quote(msg)


async def match_select(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, quote_event_id: str, *,
                       ack_unverified: bool = False) -> dict:
    """Teklif secimi isi kapatmaz (035): eslesme baslar, secim ilk adimin talep eden onayidir.
    Donus: {state, link, wa}. Baglantiyi esnafa kullanici kendisi iletir."""
    url, h, ttl = _match_link()
    row = await _sql(conn, "SELECT core.match_select(%s, %s::uuid, %s, %s, %s) AS r",
                     (intent_id, str(quote_event_id), bool(ack_unverified), h, ttl))
    state = row["r"]
    if state.get("closed"):
        from app.agent.match import archive_for_intent
        await archive_for_intent(conn, owner_id, intent_id)
        return {"state": state, "result": state.get("result")}
    prov = await match_quote(conn, intent_id)
    return {"state": state, "link": url, "wa": wa_share((prov or {}).get("provider"), url)}


async def match_quote(conn: AsyncConnection, intent_id: UUID) -> dict | None:
    cur = await conn.execute("SELECT constraints #> '{match,quote}' AS q FROM core.intents WHERE id = %s", (intent_id,))
    r = await cur.fetchone()
    return (r or {}).get("q")


async def match_view(conn: AsyncConnection, intent_id: UUID) -> dict | None:
    row = await _sql(conn, "SELECT core.match_view(%s) AS r", (intent_id,))
    return (row or {}).get("r")


async def _bid_listing(conn: AsyncConnection, intent_id: UUID) -> UUID | None:
    """Kazanani teklifle belli olan is (140) ise ilani: kisinin kendi adimi kendisine haber olmasin."""
    r = await _sql(conn, "SELECT constraints #>> '{match,quote,listing_id}' AS l FROM core.intents WHERE id = %s AND constraints #> '{match,quote}' ? 'bid_id'", (intent_id,))
    return UUID(r["l"]) if r and r["l"] else None


async def step_confirm(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, step: str) -> dict:
    lid = await _bid_listing(conn, intent_id)
    row = await _sql(conn, "SELECT core.step_confirm(%s, %s) AS r", (intent_id, step))
    state = row["r"]
    if state.get("closed"):
        from app.agent.match import archive_for_intent
        await archive_for_intent(conn, owner_id, intent_id)
    if lid:
        from app.agent import bidding
        await bidding.mark(conn, owner_id, lid)
    return state


async def match_leave(conn: AsyncConnection, intent_id: UUID, owner_id: UUID | None = None) -> None:
    lid = await _bid_listing(conn, intent_id)
    await _sql(conn, "SELECT core.match_leave(%s)", (intent_id,))
    if lid and owner_id:
        from app.agent import bidding
        await bidding.mark(conn, owner_id, lid)


async def match_relink(conn: AsyncConnection, intent_id: UUID) -> dict:
    url, h, ttl = _match_link()
    await _sql(conn, "SELECT core.match_relink(%s, %s, %s)", (intent_id, h, ttl))
    prov = await match_quote(conn, intent_id)
    return {"link": url, "wa": wa_share((prov or {}).get("provider"), url)}


def match_text(state: dict, quote: dict | None) -> str:
    """Eslesme sonrasi kullaniciya tek cumle (cekirdekten; model yok)."""
    if state.get("closed"):
        return done_text(state.get("result") or {})
    from app.agent.jobs import match_status  # dongusel ice aktarmayi onler
    cur = next((s for s in state.get("steps", []) if s["id"] == state.get("current")), None)
    if (quote or {}).get("listing_id"):      # sureli ilanin kazanani (140): kendi ekranindan onaylar, baglanti gonderilmez
        return match_status(state, quote)
    tail = (" Bağlantıyı WhatsApp'tan sen gönderirsin; onaylayınca burada görünür."
            if cur and cur["confirm"] != "self" and not cur["provider"] else "")
    return match_status(state, quote) + tail


def outcome_card(intent_id: UUID, role_scope: str, types: list[dict], *, has_quotes: bool) -> CardEnvelope:
    """'Bu is ne oldu?' karti. Teklif isteyen sonuc (needs=quote) burada yok: o, karsilastirma kartindan secilir."""
    opts = [{"id": t["key"], "label": t["label"]} for t in types if t["needs"] != "quote"]
    comps: list[dict] = []
    if has_quotes:
        comps.append({"type": "info", "id": "hint", "label": "Teklif seçtiysen",
                      "text": "Gelen bir teklifle devam ettiysen teklif ekranından seç; tutar ve esnaf oradan kaydedilir."})
    comps.append({"type": "single_select", "id": "outcome", "label": "Bu iş ne oldu?", "required": True,
                  "allow_other": False, "options": opts})
    return core_cards._env(
        intent_id, "requester", role_scope, timedelta(hours=get_settings().card_ttl_hours),
        title="Bu işi sonuçlandır",
        subtitle="Sonuç kaydedilir, iş kapanır ve açık teklif bağlantıları geçersiz olur.",
        components=comps,
        actions=[{"id": "confirm", "kind": "confirm", "label": "Kaydet ve kapat"}],  # tek dokunusla gonderilmez
    )


def done_text(result: dict) -> str:
    """Kapanistan sonra kullaniciya tek cumle (cekirdekten; model yok)."""
    q = result.get("quote") or {}
    if q:
        who = q.get("provider") or "Esnaf"
        price = q.get("price")
        amount = f" ({_tl(price)})" if price is not None else ""
        if q.get("price_source") == "bid":
            if q.get("best") == "low":
                return f"Tamamlandı: işi {who} aldı{amount}. İş iki tarafın onayıyla kapandı."
            return f"Tamamlandı: {who} aldı{amount}. İş iki tarafın onayıyla kapandı."
        if result.get("declared_by") == "both":
            return (f"Tamamlandı: {who} ile iş iki tarafın onayıyla kapandı{amount}. "
                    "Platform ödeme almaz; ödemeyi esnafla kendiniz yaparsınız.")
        return (f"Sonuç kaydedildi: {who} teklifini seçtin{amount}. İş kapandı. "
                "Platform ödeme almaz; işin ayrıntısını esnafla sen konuşursun.")
    return f"Sonuç kaydedildi: {result.get('label') or 'iş kapandı'}. İş kapandı."


def _tl(v: Any) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return str(v)
    s = f"{n:,.0f}" if n == int(n) else f"{n:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".") + " TL"
