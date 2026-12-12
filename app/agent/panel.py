"""Kullanici paneli: kim oldugu, rolleri, isleri, N3'un hatirladiklari ve bugunku kullanim.

Yalniz okur (L0); her sorgu owner_id ile ve RLS altinda calisir: kullanici yalniz kendi verisini gorur.
Hafiza silme kullanicinin hakkidir (Anayasa 6.5, 8.4).
"""

from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app.agent.flow import FlowError
from app.agent.jobs import ROLE_LABELS, list_jobs
from app.config import get_settings

KIND_LABELS = {
    "get_service": "Hizmet talebi",
    "sell_asset": "Satış",
    "create_listing": "İlan",
    "buy": "Alım",
    "rent": "Kiralama",
    "booking": "Randevu",
}
MEMORY_LABELS = {
    "preference": "Tercih",
    "feedback": "Geri bildirim",
    "rule": "Kural",
    "fact": "Bilgi",
    "experience": "Deneyim",
}


async def panel(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, verified: bool) -> dict:
    cur = await conn.execute(
        """SELECT e.id, e.status, r.name, r.attributes ->> 'label' AS label
             FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
            WHERE e.owner_id = %s AND e.source_id = %s AND e.role = 'holds_role'
              AND e.status IN ('active','proposed') AND r.kind = 'role'
            ORDER BY e.created_at""",
        (owner_id, owner_id),
    )
    role_rows = await cur.fetchall()

    # Her rolde yapilanlar: niyet turune gore toplam ve acik sayisi (rol izolasyonu: rol kenarina gore)
    cur = await conn.execute(
        """SELECT role_edge_id, kind, count(*) AS n,
                  count(*) FILTER (WHERE state NOT IN ('closed','failed','expired','cancelled')
                                     AND ttl_expires_at > now()) AS open
             FROM core.intents WHERE owner_id = %s
            GROUP BY role_edge_id, kind ORDER BY n DESC""",
        (owner_id,),
    )
    edge_role = {r["id"]: r["name"] for r in role_rows}
    acts: dict = {}
    for a in await cur.fetchall():
        rname = edge_role.get(a["role_edge_id"])
        label = (
            "Görev"
            if rname in ("council", "association") and a["kind"] == "get_service"
            else KIND_LABELS.get(a["kind"], "Diğer")
        )
        bucket = acts.setdefault(a["role_edge_id"], {})
        cur_ = bucket.setdefault(label, {"label": label, "count": 0, "open": 0})  # ayni etiket birlesir
        cur_["count"] += int(a["n"])
        cur_["open"] += int(a["open"])
    roles = [
        {
            "name": r["name"],
            "label": ROLE_LABELS.get(r["name"]) or (r["label"] or r["name"])[:40],
            "key": r["name"],
            "proposed": r["status"] == "proposed",
            "active": r["id"] == role_edge_id,
            "actions": sorted(acts.get(r["id"], {}).values(), key=lambda x: -x["count"]),
        }
        for r in role_rows
    ]

    jobs = await list_jobs(conn, owner_id, limit=50)
    counts = {
        "open": len(jobs),
        # Seni bekleyen: cevaplanacak bir sorusu olan isler. Sirada: henuz baslanmamis (coklu mesajdan doganlar).
        "need_you": sum(1 for j in jobs if j["phase"] in ("collect", "confirm", "pick_providers") and j["has_card"]),
        "queued": sum(1 for j in jobs if j["phase"] == "collect" and not j["has_card"]),
        "waiting": sum(1 for j in jobs if j["phase"] == "awaiting_quotes" and not j["quotes"]),
        "quotes": sum(j["quotes"] for j in jobs),
    }

    memories = []
    if role_edge_id is not None:  # rol izolasyonu: yalniz etkin rolun hafizasi (Anayasa 2.3)
        cur = await conn.execute(
            """SELECT id, memory_type, status, content FROM core.memories
                WHERE owner_id = %s AND role_edge_id = %s AND status <> 'archived'
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY importance DESC, created_at DESC LIMIT 20""",
            (owner_id, role_edge_id),
        )
        memories = [
            {
                "id": str(m["id"]),
                "type": MEMORY_LABELS.get(m["memory_type"], m["memory_type"]),
                "proposed": m["status"] == "proposed",
                "content": m["content"][:300],
            }
            for m in await cur.fetchall()
        ]

    cur = await conn.execute(
        "SELECT count(*) AS n FROM core.llm_calls WHERE owner_id = %s AND created_at > now() - interval '1 day'",
        (owner_id,),
    )
    used = int((await cur.fetchone())["n"])

    return {
        "level": "Doğrulanmış" if verified else "Misafir",
        "verified": verified,
        "roles": roles,
        "jobs": counts,
        "recent": [{"intent_id": j["intent_id"], "title": j["title"], "status": j["status"]} for j in jobs[:5]],
        "memories": memories,
        "usage": {"used": used, "limit": get_settings().guest_daily_llm_calls},
    }


async def forget(conn: AsyncConnection, owner_id: UUID, memory_id: UUID) -> None:
    cur = await conn.execute(
        "DELETE FROM core.memories WHERE id = %s AND owner_id = %s RETURNING id", (memory_id, owner_id)
    )
    if not await cur.fetchone():
        raise FlowError("kayıt bulunamadı", 404)
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,'user','app','inbound','memory_deleted','{}'::jsonb)""",
        (owner_id,),
    )
