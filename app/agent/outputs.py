"""Isin urettikleri: gelen teklifler, hazirlanan teklif baglantilari, yayindaki ilan, ilgilenenler.

Yalniz okur (L0); her satir kayitli bir olaydan ya da kayittan gelir. Telefon gibi iletisim bilgisi donmez.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app.agent.flow import FlowError


async def job_outputs(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> list[dict]:
    cur = await conn.execute("SELECT constraints FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id))
    intent = await cur.fetchone()  # RLS: baskasinin niyeti gorunmez
    if not intent:
        raise FlowError("iş bulunamadı", 404)
    out: list[dict] = []

    cur = await conn.execute(
        """SELECT e.created_at, n.name AS provider
             FROM core.events e
             LEFT JOIN core.auth_tokens t ON t.owner_id = e.owner_id AND t.id::text = e.external_ref_id
             LEFT JOIN core.nodes n ON n.owner_id = e.owner_id AND n.id = (t.meta ->> 'provider_node_id')::uuid
            WHERE e.owner_id = %s AND e.intent_id = %s AND e.kind = 'quote_submitted'
            ORDER BY e.created_at DESC LIMIT 50""",
        (owner_id, intent_id))
    for r in await cur.fetchall():
        out.append({"kind": "quote", "title": "Teklif · " + (r["provider"] or "Bir esnaf"), "at": r["created_at"].isoformat()})

    cid = (intent["constraints"] or {}).get("listing_id")
    if cid:
        cur = await conn.execute(
            "SELECT id, name, status, created_at FROM core.nodes WHERE id = %s AND owner_id = %s AND kind = 'listing'",
            (cid, owner_id))
        n = await cur.fetchone()
        if n:
            out.append({"kind": "listing", "title": "İlan · " + (n["name"] or "Yayındaki kayıt"),
                        "sub": "Yayında" if n["status"] == "active" else "Yayından kalktı",
                        "href": f"/is/{n['id']}", "at": n["created_at"].isoformat()})

    cur = await conn.execute(
        """SELECT payload, created_at FROM core.events
            WHERE owner_id = %s AND intent_id = %s AND kind = 'interest_received'
            ORDER BY created_at DESC LIMIT 50""",
        (owner_id, intent_id))
    for r in await cur.fetchall():
        who = ((r["payload"] or {}).get("from") or {}).get("title") or "Bir kullanıcı"
        out.append({"kind": "interest", "title": "İlgilenen · " + str(who)[:80], "at": r["created_at"].isoformat()})

    cur = await conn.execute(
        """SELECT t.created_at, t.used_at, t.expires_at < now() AS expired, n.name AS provider
             FROM core.auth_tokens t
             LEFT JOIN core.nodes n ON n.owner_id = t.owner_id AND n.id = (t.meta ->> 'provider_node_id')::uuid
            WHERE t.owner_id = %s AND t.intent_id = %s AND t.token_type = 'magic_link'
            ORDER BY t.created_at DESC LIMIT 50""",
        (owner_id, intent_id))
    for r in await cur.fetchall():
        sub = "Teklif verdi" if r["used_at"] else "Süresi doldu" if r["expired"] else "Yanıt bekleniyor"
        out.append({"kind": "link", "title": "Teklif bağlantısı · " + (r["provider"] or "Bir kişi"), "sub": sub,
                    "at": r["created_at"].isoformat()})
    return out
