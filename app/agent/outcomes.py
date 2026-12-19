"""Sonuc: her is bir sonucla kapanir (cekirdek denklem: ... x Islem = Sonuc; migration 030).

Sonuc turleri veridedir (sahipsiz `outcome` dugumleri); kodda sonuc listesi yoktur. Isi kapatan tek yol
`core.close_intent`: sonuc turu, secilen teklif ve dogrulanmamis teklif uyarisi orada denetlenir; teklifin
esnafi ve tutari olay kaydindan okunur, istemciden alinmaz. Model sonuc yazamaz; yalniz kullanicinin kart
cevabi yazar.

Iki kart:
- Karsilastirma karti ("Bu teklifi sec"): teklif secimi = `needs: quote` olan sonuc.
- "Bu is ne oldu?" karti: sozlukteki sonuclar (teklif yoksa teklif isteyenler gizlenir).

030 yuklenmemisse kapatma eski yoldan (cancelled, sonucsuz) yurur; akis bozulmaz.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions
from app.cards import core_cards
from app.cards.schema import CardEnvelope
from app.config import get_settings

GAVE_UP = "gave_up"  # "Bu isi kapat" dugmesinin sonucu (sozlukte tanimli olmali)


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
                  coalesce((attributes ->> 'matched')::boolean, false) AS matched
             FROM core.nodes
            WHERE owner_id IS NULL AND kind = 'outcome' AND status = 'active'
            ORDER BY (attributes ->> 'order')::numeric NULLS LAST, name""")
    rows = list(await cur.fetchall())
    allowed = actions.outcomes_for(kind) if kind else None
    return [r for r in rows if allowed is None or r["key"] in allowed or r["state"] == "cancelled"]


_MESSAGES = {
    "is zaten kapanmis": ("Bu iş zaten kapanmış.", 409),
    "is bulunamadi": ("İş bulunamadı.", 404),
    "sonuc: teklif secilmeli": ("Bir teklif seç.", 422),
    "sonuc: teklif bu ise ait degil": ("Bu teklif bu işe ait değil.", 422),
    "sonuc: bu islemde secilemez": ("Bu sonuç bu iş için seçilemez.", 422),
    "sonuc: dogrulanmamis teklif icin uyari onayi gerekli":
        ("Teklif doğrulanmamış: seçmeden önce uyarıyı onayla.", 422),
}


async def close_intent(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, outcome: str, *,
                       quote_event_id: str | None = None, ack_unverified: bool = False) -> dict:
    """Isi sonucla kapatir (geri alinamaz; veri silinmez). Donus: yazilan sonuc."""
    detail: dict[str, Any] = {}
    if quote_event_id:
        detail["quote_event_id"] = str(quote_event_id)
    if ack_unverified:
        detail["ack_unverified"] = True
    try:
        async with conn.transaction():  # hata olursa yalniz bu adim geri alinir (savepoint)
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
    return row["r"]


def outcome_card(intent_id: UUID, role_scope: str, types: list[dict], *, has_quotes: bool) -> CardEnvelope:
    """'Bu is ne oldu?' karti. Teklif isteyen sonuc (needs=quote) burada yok: o, karsilastirma kartindan secilir."""
    opts = [{"id": t["key"], "label": t["label"]} for t in types if t["needs"] != "quote"]
    comps: list[dict] = []
    if has_quotes:
        comps.append({"type": "info", "id": "hint", "label": "Teklif seçtiysen",
                      "text": "Gelen bir teklifi seçtiysen teklifleri karşılaştır ekranından seç; tutar ve esnaf oradan kaydedilir."})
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
