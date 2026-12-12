"""Niyet cikarimi ve dinamik kart uretimi (dogrulama + bir yeniden deneme + yedek kart)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent import prompts
from app.cards.schema import CardEnvelope, Provenance
from app.cards.validate import CardInvalid, build_envelope, fallback_draft, parse_model_draft
from app.config import get_settings
from app.llm.client import call_json, get_provider
from app.llm.redact import has_sensitive, redact
from app.tools.registry import ToolContext, run_tool


class IntentParse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    goal_summary: str = Field(min_length=1, max_length=2000)
    facts: dict[str, str | int | float | bool] = {}


@dataclass
class ChatResult:
    intent_id: UUID
    card: CardEnvelope
    notice: str | None = None


async def _parse_intent(conn: AsyncConnection, owner_id: UUID, text: str) -> IntentParse | None:
    for attempt in range(2):  # Anayasa 4.5: bir kez yeniden dene
        data, err = await call_json(
            conn, owner_id=owner_id, intent_id=None, purpose="intent_parse",
            prompt_version=prompts.INTENT_PARSE_VERSION,
            system=prompts.INTENT_PARSE_SYSTEM, user=text if attempt == 0 else f"{text}\n\n(Onceki cikti gecersizdi: {err})",
        )
        if data is not None:
            try:
                return IntentParse.model_validate(data)
            except ValidationError as e:
                err = str(e.errors()[:3])
    return None


async def _render_model_card(conn: AsyncConnection, owner_id: UUID, intent_id: UUID,
                             parsed: IntentParse, text: str):
    provider = get_provider()
    ctx_user = json.dumps({"cumle": text, "niyet": parsed.kind, "bilinenler": parsed.facts}, ensure_ascii=False)
    last_err = None
    for attempt in range(2):
        user = ctx_user if attempt == 0 else f"{ctx_user}\n\nOnceki kart gecersizdi, duzelt: {last_err}"
        data, err = await call_json(
            conn, owner_id=owner_id, intent_id=intent_id, purpose="render_card",
            prompt_version=prompts.RENDER_CARD_VERSION, system=prompts.RENDER_CARD_SYSTEM, user=user,
        )
        if data is None:
            last_err = err
            continue
        try:
            draft = parse_model_draft(data)
            return draft, Provenance(source="model", model=provider.name, prompt_version=prompts.RENDER_CARD_VERSION)
        except CardInvalid as e:
            last_err = str(e)
            await conn.execute(
                """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                   VALUES (%s,%s,'system','app','internal','card_invalid',%s)""",
                (owner_id, intent_id, Jsonb({"error": last_err[:1000], "attempt": attempt})),
            )
    return fallback_draft(), Provenance(source="fallback")


async def start_intent(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, message: str) -> ChatResult:
    s = get_settings()
    text = redact(message.strip())[:1000]
    notice = None

    # Ozel nitelikli veri dis modele gitmez (Anayasa 8.2)
    sensitive = has_sensitive(text) and get_provider().tier >= 3
    parsed = None if sensitive else await _parse_intent(conn, owner_id, text)
    if sensitive:
        notice = "Mesajınızda özel nitelikli bilgi olabilir; bu yüzden yapay zekâya gönderilmedi. Lütfen seçeneklerle devam edin."

    cur = await conn.execute(
        """INSERT INTO core.intents (owner_id, role_edge_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
           VALUES (%s,%s,%s,'active','collect',%s,%s,%s) RETURNING id""",
        (owner_id, role_edge_id, parsed.kind if parsed else "unknown",
         (parsed.goal_summary if parsed else "Belirsiz talep")[:2000],
         Jsonb({"facts": parsed.facts if parsed else {}, "sensitive_flag": sensitive}),
         datetime.now(timezone.utc) + timedelta(days=s.intent_ttl_days)),
    )
    intent_id = (await cur.fetchone())["id"]
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','chat','inbound','chat_message',%s)""",
        (owner_id, intent_id, Jsonb({"text": text})),  # maskelenmis metin saklanir
    )

    if parsed is None:
        draft, prov = fallback_draft(), Provenance(source="fallback")
    else:
        draft, prov = await _render_model_card(conn, owner_id, intent_id, parsed, text)

    card = build_envelope(draft, intent_id=intent_id, audience="requester", role_scope="personal",
                          provenance=prov, ttl=timedelta(hours=s.card_ttl_hours))
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id, actor="agent")
    await run_tool(ctx, "render_card", {"card": card})
    return ChatResult(intent_id=intent_id, card=card, notice=notice)
