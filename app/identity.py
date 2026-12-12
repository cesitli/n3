"""Misafir oturumu ve oturum cozumleme (Anayasa 15)."""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from psycopg.types.json import Jsonb

from app.config import get_settings
from app.db.pool import anon_tx, owner_tx


@dataclass
class Principal:
    owner_id: UUID
    scopes: list[str]
    role_edge_id: UUID | None
    verified: bool


async def start_guest(notice_version: str) -> tuple[str, UUID]:
    """Ham token yalnizca istemciye (httpOnly cerez) gider; DB'de SHA-256 ozeti tutulur."""
    s = get_settings()
    token = secrets.token_urlsafe(32)
    h = hashlib.sha256(token.encode("utf-8")).digest()
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT core.start_guest(%s, %s) AS id", (h, timedelta(days=s.guest_ttl_days)))
        owner_id = (await cur.fetchone())["id"]
    async with owner_tx(owner_id) as conn:
        # Aydinlatma metni kisisel veri islenmeden ONCE gosterildi (Anayasa 15.2)
        await conn.execute(
            """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s,'user','app','inbound','privacy_notice_ack',%s)""",
            (owner_id, Jsonb({"notice_version": notice_version})),
        )
    return token, owner_id


async def resolve(token: str | None) -> Principal | None:
    if not token or len(token) > 200:
        return None
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT o_owner_id, o_scopes FROM core.resolve_session(%s)", (token,))
        row = await cur.fetchone()
    if not row:
        return None
    owner_id = row["o_owner_id"]
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute(
            """SELECT e.id FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
                WHERE e.owner_id = %s AND e.source_id = %s AND e.role = 'holds_role'
                  AND e.status = 'active' AND r.kind = 'role' AND r.name = 'personal' LIMIT 1""",
            (owner_id, owner_id),
        )
        edge = await cur.fetchone()
        cur = await conn.execute(
            "SELECT 1 FROM core.identities WHERE owner_id = %s AND kind = 'phone' AND verified_at IS NOT NULL LIMIT 1",
            (owner_id,),
        )
        verified = await cur.fetchone() is not None
    return Principal(owner_id=owner_id, scopes=list(row["o_scopes"] or []),
                     role_edge_id=edge["id"] if edge else None, verified=verified)
