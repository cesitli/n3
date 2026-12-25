"""Ilan sahnesi (088): logodaki adam ilandaki isi yapar.

Sahne ilana degil, turun ve islemin kendisine aittir (core.scenes: tur x islem x yan). Turler ve islemler veridedir;
burada hicbiri icin kod yoktur. Uretim arka plandadir (worker.py): model onerir (schema.py denetler), cekirdek cizer
(draw.py), model cizime bakip ilani anlatiyor mu diye puanlar. Hazir sahne yoksa ilanin basligi duz tabelada gorunur.
"""
from __future__ import annotations

import logging
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from pydantic import ValidationError

from app.scenes import draw
from app.scenes.schema import Sahne

log = logging.getLogger("n3.scenes")


def path(scene_id: str) -> str:
    return f"/sahne/{scene_id}.svg"


async def find(conn: AsyncConnection, attrs: dict) -> str | None:
    """Kaydin hazir sahnesinin kimligi; tur yoksa ya da sahne hazir degilse None."""
    if not attrs.get("type"):
        return None
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.scene_for(%s, %s, %s) AS id",
                                     (attrs["type"], attrs.get("kind"), attrs.get("side")))
            i = (await cur.fetchone())["id"]
    except psycopg.Error as e:   # 088 kurulu degil: duz tabela
        log.info("sahne okunamadi: %s", e)
        return None
    return str(i) if i else None


async def svg(conn: AsyncConnection, scene_id: UUID, *, moving: bool = True) -> str | None:
    """Sahnenin SVG'si. Kayit her acilista yeniden dogrulanir: cizime yalniz sema gecer."""
    body = (await (await conn.execute("SELECT core.scene_body(%s) AS b", (scene_id,))).fetchone())["b"]
    if body is None:
        return None
    try:
        return draw.svg(Sahne.model_validate(body), moving=moving)
    except ValidationError as e:
        log.warning("sahne kaydi gecersiz (%s): %s", scene_id, e.errors()[:1])
        return None
