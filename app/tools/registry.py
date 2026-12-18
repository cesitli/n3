"""Arac kaydi (Anayasa 3-4, Sozlesmeler 8).

- Ajan ve cekirdek yalnizca burada kayitli araclari cagirabilir.
- Her aracin seviyesi koddadir; model degistiremez. L4 araci kayda hic girmez.
- L2 ve uzeri: telefon dogrulanmis kullanici (Anayasa 15.3).
- L3: her seferinde acik kullanici onayi (ctx.user_confirmed).
- Her cagri events'e iz birakir; adim butcesi asilirsa durulur.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from app.config import get_settings


class Level(IntEnum):
    SYSTEM = -1  # cekirdek ici (oturum, dogrulama)
    L0 = 0       # oku
    L1 = 1       # oner (etkinlesmez)
    L2 = 2       # geri alinabilir eylem
    L3 = 3       # geri alinamaz eylem: her seferinde acik onay
    # L4: yasak. Kayda girmez.


class ToolDenied(Exception):
    pass


class PhoneRequired(ToolDenied):
    """L2+ adim, telefonu dogrulanmamis kullanici. Arayuz bunu gorunce dogrulama penceresini acar."""


@dataclass
class ToolContext:
    conn: AsyncConnection
    owner_id: UUID
    role_edge_id: UUID | None
    intent_id: UUID | None = None
    verified: bool = False           # Seviye 1 kimlik (OTP)
    user_confirmed: bool = False     # bu eylem icin acik onay
    actor: str = "agent"             # 'agent' | 'user' | 'system'
    max_steps: int = 12
    steps: int = 0
    trace: list[str] = field(default_factory=list)


Handler = Callable[[ToolContext, Any], Awaitable[Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    level: Level
    input_model: type[BaseModel]
    handler: Handler
    summary: str


_REGISTRY: dict[str, Tool] = {}


def register(name: str, level: Level, input_model: type[BaseModel], summary: str):
    if level > Level.L3:
        raise ValueError("L4 araci kaydedilemez")

    def deco(fn: Handler) -> Handler:
        if name in _REGISTRY:
            raise ValueError(f"arac zaten kayitli: {name}")
        _REGISTRY[name] = Tool(name, level, input_model, fn, summary)
        return fn

    return deco


def get_tool(name: str) -> Tool:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise ToolDenied(f"kayitli olmayan arac: {name}") from None


def list_tools() -> list[Tool]:
    return list(_REGISTRY.values())


async def run_tool(ctx: ToolContext, name: str, args: dict | BaseModel) -> Any:
    tool = get_tool(name)
    ctx.steps += 1
    if ctx.steps > ctx.max_steps:
        raise ToolDenied("adim butcesi asildi")

    if tool.level >= Level.L2 and not ctx.verified and not get_settings().dev_allow_unverified_l2:
        raise PhoneRequired("Bu adım için telefon doğrulaması gerekiyor.")
    if tool.level >= Level.L3 and not ctx.user_confirmed:
        raise ToolDenied("Bu eylem açık onayınız olmadan yapılamaz.")

    parsed = args if isinstance(args, tool.input_model) else tool.input_model.model_validate(args)
    result = await tool.handler(ctx, parsed)

    ctx.trace.append(name)
    await ctx.conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s, %s, %s, 'tool', 'internal', 'tool_called', %s)""",
        (ctx.owner_id, ctx.intent_id, ctx.actor,
         Jsonb({"tool": name, "level": int(tool.level), "dev_unverified": tool.level >= Level.L2 and not ctx.verified})),
    )
    return result
