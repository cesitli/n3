"""Hediye izni (veritabani: 139_customer_contact.sql). Fatura icin alinan adres ve telefon hediye icin kullanilamaz (KVKK:
amacla sinirlilik); kisi odeme adiminda ayrica ve istege bagli izin verirse ad, telefon ve adres sifreli saklanir.

- Kutu bos gelir; isaretlenmemesi odemeyi etkilemez. Kisi Kredim'den diledigi an vazgecer, bilgi o anda silinir.
- Yonetim listesini yalniz finans yoneticisi acar; yalniz odemesi tamamlanmis kisiler gorunur, her acilis denetim izine yazilir."""
from __future__ import annotations

import json
import logging
from uuid import UUID

from psycopg import AsyncConnection

from app.agent.flow import FlowError
from app.privacy import seal

log = logging.getLogger("n3.gifts")
WORDING = "hediye-1"      # ekrandaki izin metninin surumu; metin degisirse artar
FIELDS = ("name", "phone", "address", "district", "city")


async def _one(conn: AsyncConnection, sql: str, args=()) -> dict | None:
    return await (await conn.execute(sql, args)).fetchone()


async def installed(conn: AsyncConnection) -> bool:
    return bool((await _one(conn, "SELECT to_regclass('core.gift_consents') IS NOT NULL AS ok"))["ok"])


async def mine(conn: AsyncConnection) -> dict:
    """open: izin sorulabilir mi (139 kurulu ve sifreleme acik); given: izin verildigi gun."""
    from app.credit import _when

    if not await installed(conn):
        return {"open": False, "given": None}
    r = await _one(conn, "SELECT given_at FROM core.gift_consents WHERE withdrawn_at IS NULL")
    return {"open": seal.ready(), "given": _when(r["given_at"]) if r else None}


async def give(conn: AsyncConnection, owner_id: UUID, billing: dict) -> None:
    if not seal.ready() or not await installed(conn):
        raise FlowError("Hediye izni şu an kaydedilemiyor. Kutunun işaretini kaldırıp devam edebilirsin.", 503)
    text = json.dumps({k: billing[k] for k in FIELDS if billing.get(k)}, ensure_ascii=False)
    await conn.execute("SELECT core.gift_consent_give(%s, %s)", (seal.seal(text, f"gift:{owner_id}"), WORDING))


async def end(conn: AsyncConnection) -> dict:
    if await installed(conn):
        await conn.execute("SELECT core.gift_consent_end()")
    return {"ok": True}


async def admin_list(conn: AsyncConnection) -> dict:
    from app.admin import _q
    from app.credit import _when

    if not await installed(conn):
        raise FlowError("Bu bölüm için veritabanı adımı (139) çalıştırılmalı.", 503)
    items = []
    for r in await _q(conn, "SELECT * FROM core.admin_gifts()"):
        try:
            c = json.loads(seal.unseal(r["contact"], f"gift:{r['owner_id']}"))
        except seal.SealError:
            log.error("hediye adresi acilamadi: %s", r["owner_id"])
            continue
        items.append({**{k: c.get(k) or "" for k in FIELDS}, "given_on": _when(r["given_at"])})
    return {"items": items}
