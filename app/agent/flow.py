"""Dilim 1 akisi: cevap -> onay -> kisi secimi -> magic link + wa.me -> teklifler -> karsilastirma.

Niyet asamasi (intents.phase) cekirdekte yurur; model hangi aracin cagrilacagina karar vermez
(Sozlesmeler 2: dugmenin araca baglanmasi cekirdegin isidir).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app.cards import core_cards
from app.cards.schema import CardAnswer, CardEnvelope
from app.cards.validate import AnswerInvalid, validate_answers
from app.config import get_settings
from app.tools.registry import ToolContext, ToolDenied, run_tool

NOT_SHARED = {"text", "photo_upload"}  # serbest metin ve fotograf saglayiciya gitmez (veri minimizasyonu)


class FlowError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


async def load_card(conn: AsyncConnection, owner_id: UUID, card_id: UUID) -> CardEnvelope:
    cur = await conn.execute(
        """SELECT payload FROM core.events
            WHERE owner_id = %s AND kind = 'card_rendered' AND payload ->> 'card_id' = %s
            ORDER BY created_at DESC LIMIT 1""",
        (owner_id, str(card_id)),
    )
    row = await cur.fetchone()
    if not row:
        raise FlowError("kart bulunamadı", 404)
    return CardEnvelope.model_validate(row["payload"])


async def load_intent(conn: AsyncConnection, intent_id: UUID) -> dict:
    cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s FOR UPDATE", (intent_id,))
    row = await cur.fetchone()  # RLS: baskasinin niyeti hic gorunmez
    if not row:
        raise FlowError("niyet bulunamadı", 404)
    if row["state"] in ("closed", "failed", "expired", "cancelled"):
        raise FlowError("bu talep kapanmış", 409)
    return row


async def _already_answered(conn: AsyncConnection, owner_id: UUID, card_id: UUID) -> bool:
    cur = await conn.execute(
        """SELECT 1 FROM core.events WHERE owner_id = %s AND kind = 'card_answered'
             AND payload ->> 'card_id' = %s LIMIT 1""",
        (owner_id, str(card_id)),
    )
    return await cur.fetchone() is not None


async def answer_card(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None,
                      ans: CardAnswer) -> CardEnvelope:
    s = get_settings()
    ttl = timedelta(hours=s.card_ttl_hours)
    card = await load_card(conn, owner_id, ans.card_id)
    intent = await load_intent(conn, card.intent_id)
    if await _already_answered(conn, owner_id, card.card_id):
        raise FlowError("bu kart zaten cevaplandı", 409)
    try:
        clean = validate_answers(card, ans)
    except AnswerInvalid as e:
        raise FlowError(str(e), 422) from e

    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id,
                      intent_id=card.intent_id, actor="user")
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','app','inbound','card_answered',%s)""",
        (owner_id, card.intent_id, Jsonb({"card_id": str(card.card_id), "action": ans.action, "answers": clean})),
    )

    phase = intent["phase"]
    constraints = dict(intent["constraints"] or {})

    if phase == "collect":
        summary = []
        for c in card.components:
            if c.id in clean:
                summary.append({"id": c.id, "label": c.label,
                                "value": core_cards.describe_answer(c, clean[c.id]),
                                "shared": c.type not in NOT_SHARED and clean[c.id]["state"] == "answered"})
        constraints["answers"] = summary
        constraints["raw_answers"] = {k: v["value"] for k, v in clean.items() if v["state"] == "answered"}
        constraints["collect_card_id"] = str(card.card_id)
        await _set_phase(conn, card.intent_id, "confirm", constraints, state="awaiting_user")
        nxt = core_cards.confirm_card(card.intent_id, card.role_scope, summary, ttl)

    elif phase == "confirm":
        ok = ans.action == "confirm" and clean.get("ok", {}).get("value") is True
        if not ok:
            # Duzelt: ayni soru kartini yeni kimlikle, onceki cevaplar on-dolu olarak ver
            prev = await load_card(conn, owner_id, UUID(constraints["collect_card_id"]))
            nxt = prev.model_copy(update={"card_id": uuid4(), "expires_at": datetime.now(timezone.utc) + ttl,
                                       "prefill": _prefill_from(constraints)})
            await _set_phase(conn, card.intent_id, "collect", constraints, state="active")
        else:
            await _set_phase(conn, card.intent_id, "pick_providers", constraints, state="awaiting_user")
            nxt = core_cards.contact_pick_card(card.intent_id, card.role_scope, ttl)
    else:
        raise FlowError("bu aşamada kart cevabı beklenmiyor", 409)

    await run_tool(ctx, "render_card", {"card": nxt})
    return nxt


def _prefill_from(constraints: dict) -> dict:
    # Duzelt'te onceki cevaplar on-dolu gelir (Sozlesmeler 1.1)
    return dict(constraints.get("raw_answers") or {})


async def _set_phase(conn: AsyncConnection, intent_id: UUID, phase: str, constraints: dict, *, state: str) -> None:
    await conn.execute(
        "UPDATE core.intents SET phase = %s, state = %s, constraints = %s WHERE id = %s",
        (phase, state, Jsonb(constraints), intent_id),
    )


async def pick_providers(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, *,
                         intent_id: UUID, contacts: list[dict], verified: bool) -> list[dict]:
    """Secilen kisiler icin teklif istegi + magic link + wa.me baglantisi uretir.
    Gonderim YAPILMAZ: kullanici wa.me dugmesine kendisi basar (L3, kullanici eylemi)."""
    intent = await load_intent(conn, intent_id)
    if intent["phase"] not in ("pick_providers", "awaiting_quotes"):
        raise FlowError("önce özeti onaylayın", 409)

    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id,
                      verified=verified, actor="user")
    answers = (intent["constraints"] or {}).get("answers", [])
    share = [{"label": a["label"][:80], "value": a["value"][:200]} for a in answers if a.get("shared")]
    shared_text = "; ".join(f"{f['label']}: {f['value']}" for f in share)[:280] or intent["goal_summary"][:280]

    try:
        picked = await run_tool(ctx, "contact_pick", {"contacts": contacts, "purpose": "teklif_istegi"})
        req_id = await run_tool(ctx, "create_quote_request", {"share_fields": share})
        out = []
        for p in picked:
            link = await run_tool(ctx, "generate_magic_link", {
                "provider_node_id": p["node_id"], "quote_request_id": req_id, "shared_text": shared_text})
            wa = await run_tool(ctx, "build_wa_link", {"phone_e164": p["phone_e164"], "name": p["name"], "link": link})
            out.append({"provider_node_id": str(p["node_id"]), "name": p["name"], "wa_link": wa})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    except ValueError as e:
        raise FlowError(str(e), 422) from e

    await conn.execute(
        "UPDATE core.intents SET phase = 'awaiting_quotes', state = 'awaiting_external' WHERE id = %s",
        (intent_id,),
    )
    return out


async def quotes_card(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent_id: UUID) -> CardEnvelope:
    cur = await conn.execute("SELECT id FROM core.intents WHERE id = %s", (intent_id,))
    if not await cur.fetchone():
        raise FlowError("niyet bulunamadı", 404)
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id, actor="user")
    quotes = await run_tool(ctx, "read_quotes", {})
    card = await run_tool(ctx, "compare_quotes", {"quotes": quotes})
    await run_tool(ctx, "render_card", {"card": card})
    return card
