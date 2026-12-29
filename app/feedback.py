"""Ekran goruntulu geri bildirim (128). Kisi bir ya da birkac neden isaretler, isterse yazar, ekranin resmi eklenir; yonetim bir sonuca
baglar ve sonuc kisiye doner. Nedenler ve sonuclar sozluktedir (db/seed/feedback.json), kodda yazmaz.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import images
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.version import RUNNING_COMMIT

SEED_PATH = Path(__file__).resolve().parent.parent / "db" / "seed" / "feedback.json"
_SECRET = re.compile(r"[A-Za-z0-9_-]{37,}")      # adresteki baglanti anahtari (is kimligi 36 harftir, kalir)


@lru_cache(maxsize=1)
def book() -> dict[str, dict[str, dict]]:
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    return {k: {x["key"]: x for x in data[k]} for k in ("kinds", "results")}


class _Text(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("note", "answer", check_fields=False)
    @classmethod
    def _txt(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v


class FeedbackIn(_Text):
    kinds: Annotated[list[Annotated[str, Field(max_length=40)]], Field(min_length=1, max_length=20)]
    note: Annotated[str | None, Field(max_length=500)] = None
    page: Annotated[str, Field(max_length=300)] = "/"
    intent_id: UUID | None = None
    width: Annotated[int, Field(ge=0, le=20000)] = 0
    height: Annotated[int, Field(ge=0, le=20000)] = 0


class FeedbackDecideIn(_Text):
    result: Annotated[str, Field(max_length=40)]
    answer: Annotated[str | None, Field(max_length=300)] = None


async def _q(conn: AsyncConnection, sql: str, args: tuple = ()) -> list[dict]:
    try:
        async with conn.transaction():
            return await (await conn.execute(sql, args)).fetchall()
    except errors.UndefinedFunction as e:      # 128 calistirilmadi
        raise FlowError("Geri bildirim henüz açılmadı.", 503) from e
    except errors.ProgramLimitExceeded as e:
        raise FlowError("Bugün için bildirim sınırına ulaştın. Yarın yeniden gönderebilirsin.", 429) from e
    except errors.NoDataFound as e:
        raise FlowError("Bulunamadı ya da zaten karara bağlanmış.", 404) from e
    except errors.InsufficientPrivilege as e:
        raise FlowError("Bu işlem için yönetici yetkin yok.", 403) from e


async def add(conn: AsyncConnection, body: FeedbackIn) -> dict:
    kinds = [k for k in book()["kinds"] if k in body.kinds]      # sozluk sirasiyla, her biri bir kez
    if len(kinds) != len(set(body.kinds)):
        raise FlowError("Listeden bir neden seç.", 422)
    ctx = {"page": _SECRET.sub("…", body.page.split("?")[0].split("#")[0]), "screen": f"{body.width}x{body.height}", "version": RUNNING_COMMIT,
           **({"intent_id": str(body.intent_id)} if body.intent_id else {})}
    return {"id": str((await _q(conn, "SELECT core.feedback_add(%s, %s, %s) AS id", (kinds, body.note, Jsonb(ctx))))[0]["id"])}


async def add_shot(conn: AsyncConnection, feedback_id: UUID, data: bytes) -> dict:
    """Ekranin resmi: yapisi denetlenir, ust verisi atilir (app/images.py)."""
    try:
        body = images.clean_jpeg(data)
    except ValueError as e:
        raise FlowError(str(e), 422) from e
    if not (await _q(conn, "SELECT core.feedback_shot_add(%s, %s) AS ok", (feedback_id, body)))[0]["ok"]:
        raise FlowError("Bu bildirime resim eklenemiyor.", 409)
    return {"ok": True}


def _labels(kinds: list[str]) -> str:
    return ", ".join(book()["kinds"].get(k, {}).get("label", k) for k in kinds)


async def mine(conn: AsyncConnection) -> dict:
    """Secenekler ve kisinin son bildirimleri; sonuclanip gorulmeyenler "new" ile gelir."""
    b = book()
    out = []
    for r in await _q(conn, "SELECT * FROM core.feedback_mine(5)"):
        x = {"id": str(r["id"]), "label": _labels(r["kinds"]), "note": r["note"],
             "at": r["created_at"].isoformat()}
        if r["result"]:
            end = b["results"].get(r["result"], {})
            x |= {"result": end.get("label", "Sonuçlandı"), "say": end.get("say", "Bildirdiğin sonuçlandı."), "answer": r["answer"], "new": not r["seen"]}
        out.append(x)
    return {"kinds": [{"id": k, "label": x["label"]} for k, x in b["kinds"].items()], "mine": out}


async def seen(conn: AsyncConnection, feedback_id: UUID) -> dict:
    return {"ok": bool((await _q(conn, "SELECT core.feedback_seen(%s) AS ok", (feedback_id,)))[0]["ok"])}


async def waiting(conn: AsyncConnection) -> dict | None:
    """Yonetim ekrani: karar bekleyen bildirimler (128 calistirilmadiysa None)."""
    try:
        rows = await _q(conn, "SELECT * FROM core.admin_feedback(50)")
    except FlowError as e:
        if e.status != 503:
            raise
        return None
    b = book()
    return {"total": rows[0]["waiting"] if rows else 0, "results": [{"id": k, "label": x["label"]} for k, x in b["results"].items()],
            "items": [{"id": str(r["id"]), "label": _labels(r["kinds"]), "note": r["note"],
                       "context": r["context"], "shot": r["has_shot"], "member": r["verified"], "at": r["created_at"].isoformat()} for r in rows]}


async def shot(conn: AsyncConnection, feedback_id: UUID) -> bytes:
    if (body := (await _q(conn, "SELECT core.admin_feedback_shot(%s) AS b", (feedback_id,)))[0]["b"]) is None:
        raise FlowError("Resim yok ya da süresi doldu.", 404)
    return bytes(body)


async def decide(conn: AsyncConnection, feedback_id: UUID, body: FeedbackDecideIn) -> dict:
    if body.result not in book()["results"]:
        raise FlowError("Listeden bir sonuç seç.", 422)
    await _q(conn, "SELECT core.admin_feedback_decide(%s, %s, %s) AS x", (feedback_id, body.result, body.answer))
    return {"ok": True}
