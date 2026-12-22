"""Ilan ve talep resimleri (093): ise eklenir, is yayindayken ilanda gorunur (Anayasa 13.11).

Kural butun tur ve islemler icin birdir: yayinlanabilen her ise resim eklenir. Resimlerin tek kaynagi
core.page_images'tir (kind = 'photo', sirasi pos); yayindaki kayda match.preview uzerinden yazilir. Dosyanin yapisi
app/images.py'de denetlenir, ust verisi (konum, cihaz, tarih) saklanmadan atilir. Resim modele gitmez.
"""
from __future__ import annotations

import logging
from uuid import UUID

from psycopg import AsyncConnection, errors

from app import actions, images
from app.agent.flow import FlowError

log = logging.getLogger("n3.photos")
MAX_PHOTOS = 8      # core.job_photo_add ile ayni; kartin photo_upload siniri da budur


async def ids(conn: AsyncConnection, intent_id: UUID) -> list[str]:
    """Isin resimleri, sirasiyla; ilki kapak."""
    try:
        async with conn.transaction():
            cur = await conn.execute(
                "SELECT id FROM core.page_images WHERE intent_id = %s AND kind = 'photo' ORDER BY pos, id", (intent_id,))
            return [str(x["id"]) for x in await cur.fetchall()]
    except (errors.UndefinedColumn, errors.UndefinedTable) as e:   # 093 kurulu degil: resimsiz
        log.info("resimler okunamadi: %s", e)
        return []


async def _job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    from app.agent.match import _intent   # match bu modulu yukler

    return await _intent(conn, owner_id, intent_id)


def _refused(r: dict) -> str | None:
    """Bu ise resim eklenemiyorsa nedeni."""
    c = r["constraints"] or {}
    kind = c.get("route") or r["kind"]
    if c.get("sensitive_flag") or r["role_sensitive"]:
        return "Bu iş özel nitelikli bilgi içerdiği için resim eklenmez."
    if actions.is_setup(kind) or actions.is_plan(kind) or actions.is_record(kind):
        return "Bu işte yayınlanan bir ilan ya da talep yok; resim eklenmez."
    return None


async def view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    r = await _job(conn, owner_id, intent_id)
    return {"photos": r["photos"], "max": MAX_PHOTOS, "blocked": _refused(r)}


async def add(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, data: bytes) -> dict:
    """Sona bir resim ekler; is yayindaysa ilanda hemen gorunur."""
    if why := _refused(await _job(conn, owner_id, intent_id)):
        raise FlowError(why, 409)
    try:
        body = images.clean_jpeg(data)
    except ValueError as e:
        raise FlowError(str(e), 422) from e
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.job_photo_add(%s, %s)", (intent_id, body))
    except errors.NoDataFound as e:
        raise FlowError("iş bulunamadı", 404) from e
    except errors.ProgramLimitExceeded as e:
        raise FlowError(f"Resim sınırı doldu. Bir ilana en çok {MAX_PHOTOS} resim eklenir.", 409) from e
    except errors.UndefinedFunction as e:
        raise FlowError("resim ekleme henüz kurulmadı", 503) from e
    return await _changed(conn, owner_id, intent_id)


async def arrange(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, want: list[UUID]) -> dict:
    """Resimler tam olarak bu liste olur: sirasi degisir, listede olmayan silinir."""
    await _job(conn, owner_id, intent_id)
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.job_photos_set(%s, %s)", (intent_id, want))
    except errors.InvalidParameterValue as e:
        raise FlowError("Resimlerden biri artık yok. Sayfayı yenileyip tekrar dene.", 409) from e
    except errors.UndefinedFunction as e:
        raise FlowError("resim ekleme henüz kurulmadı", 503) from e
    return await _changed(conn, owner_id, intent_id)


async def _changed(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    from app.agent.match import refresh_listing

    live = await refresh_listing(conn, owner_id, intent_id)
    return {"photos": await ids(conn, intent_id), "live": live}
