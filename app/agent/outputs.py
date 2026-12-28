"""Isin urettikleri: gelen teklifler, hazirlanan teklif baglantilari, yayindaki ilan, ilgilenenler.

Yalniz okur (L0); her satir kayitli bir olaydan ya da kayittan gelir. Telefon gibi iletisim bilgisi donmez.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection, errors

from app.agent.flow import FlowError


async def job_outputs(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> list[dict]:
    cur = await conn.execute("SELECT constraints FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id))
    intent = await cur.fetchone()  # RLS: baskasinin niyeti gorunmez
    if not intent:
        raise FlowError("iş bulunamadı", 404)
    out: list[dict] = []

    cur = await conn.execute(
        """SELECT e.id, e.created_at, e.verified, e.payload -> 'answers' -> 'price' ->> 'value' AS price,
                  e.payload -> 'answers' -> 'when' ->> 'value' AS when_key, n.name AS provider
             FROM core.events e
             LEFT JOIN core.auth_tokens t ON t.owner_id = e.owner_id AND t.id::text = e.external_ref_id
             LEFT JOIN LATERAL (SELECT (t.meta ->> 'provider_node_id')::uuid AS id OFFSET 0) p ON true      -- OFFSET 0: jobs.LISTING_ID
             LEFT JOIN core.nodes n ON n.owner_id = e.owner_id AND n.id = p.id
            WHERE e.owner_id = %s AND e.intent_id = %s AND e.kind = 'quote_submitted'
            ORDER BY e.created_at DESC LIMIT 50""",
        (owner_id, intent_id))
    for r in await cur.fetchall():
        # Tutar esnafin kendi beyanidir (teklif); model fiyat uretmez.
        out.append({"kind": "quote", "title": "Teklif · " + (r["provider"] or "Bir esnaf"), "at": r["created_at"].isoformat(),
                    "status": "Geldi", "tone": "ok", "source": "doğrulanmış" if r["verified"] else "doğrulanmamış",
                    "amount": _amount(r["price"]),
                    # vekilin onerisi icin (core_cards.recommend_quote); ekrana degil kurala gider
                    "rank": {"id": str(r["id"]), "price": r["price"], "when_key": r["when_key"],
                             "verified": bool(r["verified"]), "received_at": r["created_at"].isoformat()}})

    # Belge akisinin sonucu (062): kesilen belge
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT id, title, year, seq, total_kurus, voided_at, created_at FROM core.documents
                    WHERE owner_id = %s AND intent_id = %s""", (owner_id, intent_id))
            d = await cur.fetchone()
    except errors.UndefinedTable:
        d = None
    if d:
        from app.documents import number_of, tl
        out.append({"kind": "document", "title": f"{d['title']} · No {number_of(d['year'], d['seq'])}",
                    "sub": tl(d["total_kurus"]) or "", "status": "İptal" if d["voided_at"] else "Kesildi",
                    "tone": "off" if d["voided_at"] else "ok", "source": "yalnız sen",
                    "href": f"/belgeler/{d['id']}", "at": d["created_at"].isoformat()})

    cid = (intent["constraints"] or {}).get("listing_id")
    if cid:
        cur = await conn.execute(
            "SELECT id, name, status, created_at FROM core.nodes WHERE id = %s AND owner_id = %s AND kind = 'listing'",
            (cid, owner_id))
        n = await cur.fetchone()
        if n:
            out.append({"kind": "listing", "title": "İlan · " + (n["name"] or "Yayındaki kayıt"),
                        "sub": "Yayında" if n["status"] == "active" else "Yayından kalktı",
                        "status": "Yayında" if n["status"] == "active" else "Kalktı",
                        "tone": "ok" if n["status"] == "active" else "off", "source": "herkese açık",
                        "href": f"/is/{n['id']}", "at": n["created_at"].isoformat()})

    cur = await conn.execute(
        """SELECT payload, created_at FROM core.events
            WHERE owner_id = %s AND intent_id = %s AND kind = 'interest_received'
            ORDER BY created_at DESC LIMIT 50""",
        (owner_id, intent_id))
    for r in await cur.fetchall():
        who = ((r["payload"] or {}).get("from") or {}).get("title") or "Bir kullanıcı"
        out.append({"kind": "interest", "title": "İlgilenen · " + str(who)[:80], "at": r["created_at"].isoformat(),
                    "status": "Yeni", "tone": "new", "source": "platform"})

    cur = await conn.execute(
        """SELECT t.created_at, t.used_at, t.expires_at < now() AS expired, n.name AS provider
             FROM core.auth_tokens t
             LEFT JOIN LATERAL (SELECT (t.meta ->> 'provider_node_id')::uuid AS id OFFSET 0) p ON true
             LEFT JOIN core.nodes n ON n.owner_id = t.owner_id AND n.id = p.id
            WHERE t.owner_id = %s AND t.intent_id = %s AND t.token_type = 'magic_link'
              AND 'submit_quote' = ANY (t.scopes)   -- adim (035) ve oda (038) baglantilari teklif istegi degildir
            ORDER BY t.created_at DESC LIMIT 50""",
        (owner_id, intent_id))
    for r in await cur.fetchall():
        sub = "Teklif verdi" if r["used_at"] else "Süresi doldu" if r["expired"] else "Yanıt bekleniyor"
        out.append({"kind": "link", "title": "Teklif bağlantısı · " + (r["provider"] or "Bir kişi"), "sub": sub,
                    "status": "Teklif verdi" if r["used_at"] else "Süresi doldu" if r["expired"] else "Bekliyor",
                    "tone": "ok" if r["used_at"] else "off" if r["expired"] else "wait", "source": "rehber",
                    "at": r["created_at"].isoformat()})
    return out


def _amount(v: object) -> str | None:
    """Esnafin yazdigi tutar: 12500 -> '12.500 ₺'. Sayi degilse gosterilmez."""
    try:
        n = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return f"{n:,.0f}".replace(",", ".") + " ₺"
