"""Ilan sahnelerini ureten arka plan gorevi (088).

  python -m app.scenes.worker     # 10 dakikada bir (systemd timer / cron); ayni anda iki kopya zarar vermez

Siradaki tur x islem icin: model duran sahneyi cizer, sonra hareketini tarif eder; cekirdek ikisini denetler
(schema.py) ve boyar; model resme bakip ilani anlatiyor mu diye puanlar (iki bagimsiz bakis). Net degilse en cok uc
cizim yapilir, en iyisi kalir. Hicbiri gecmezse sahne siraya doner ve 30 dakika sonra bastan cizilir; ucuncu calismada
da olmazsa kapanir ve ilanda duz tabela kalir (islemi tabeladaki baslik zaten soyler). Model kapaliyken hicbir sey yapmaz.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app import actions, catalog
from app.config import get_settings
from app.db.pool import anon_tx, close_pool, owner_tx
from app.llm.client import BudgetExceeded, call_json, get_provider
from app.scenes import prompts
from app.scenes.schema import Cizim, Hareket, Sahne

log = logging.getLogger("n3.scenes")

# Dusunme uzun surer; bekleyen kullanici yok
LONG = {"max_tokens": 24000, "timeout_s": 280.0}
SIDE = {"supply": "sunan", "demand": "arayan"}
LOOKS, PASS = 2, 4     # cizime kac kez bakilir, her bakisin en dusuk puani (tek bakis oynak)
DRAWS, CLEAR = 3, 9    # en cok kac cizim; bakislarin toplami buna varirsa aramayi birak (5+4)
SPENT = 420.0          # bu kadar saniye gectiyse yeni cizime baslama (088: kilit 15 dakika sonra duser)


class Unusable(Exception):
    """Model cevap vermedi ya da cevabi sahne degil."""


def subject(t: catalog.Type, a: actions.Action, side: str) -> str:
    """Modele giden tek bilgi: turun ve islemin adi, tanimi."""
    up = [p.label for k in catalog.path(t.key)[1:] if (p := catalog.get(k))]
    return (f"İlan: {t.label}" + (f" (üst tür: {', '.join(up[:2])})" if up else "")
            + (f" (ilgili sözcükler: {', '.join(t.words[:6])})" if t.words else "") + f". İşlem: {a.label}"
            + (f" ({a.hint.rstrip('.')})" if a.hint else "") + f". İlanı veren: {SIDE[side]}.")


async def _ask(conn: AsyncConnection, owner: UUID, system: str, user: str, **options) -> dict:
    data, err = await call_json(conn, owner_id=owner, intent_id=None, purpose="scene", prompt_version=prompts.VERSION,
                                system=system, user=user, **options)
    if data is None:
        raise Unusable(err or "cevap yok")
    return data


async def _draw(conn: AsyncConnection, owner: UUID, said: str, note: str) -> Sahne:
    try:
        still = Cizim.model_validate(await _ask(conn, owner, prompts.DRAW, said + note, **LONG))
        parts = {"nesne": {f"n{i}": p.model_dump() for i, p in enumerate(still.nesne)},
                 "on": {f"o{i}": p.model_dump() for i, p in enumerate(still.on)}, "adam": still.adam.model_dump()}
        move = Hareket.model_validate(await _ask(
            conn, owner, prompts.MOVE, said + "\nSahne: " + json.dumps(parts, ensure_ascii=False), **LONG))
        return Sahne(cizim=still, hareket=move)
    except ValidationError as e:
        raise Unusable(f"sema: {e.errors()[:1]}") from e


def fits(saw: dict) -> bool:
    """Bakan modelin cevabi: is belli, adamin eli ise degiyor, uygunsuz degil. Eksik cevap gecmez."""
    n = saw.get("puan")
    return saw.get("uygunsuz") is False and saw.get("alet") is True and saw.get("nesne") is True \
        and type(n) in (int, float) and n >= PASS


async def make(conn: AsyncConnection, owner: UUID, t: catalog.Type, a: actions.Action, side: str) -> Sahne | None:
    """Denetimden gecen cizimlerin en yuksek puanlisi; hicbiri gecmediyse None.

    Elde gecerli cizim yokken model hatasi olursa Unusable."""
    from app.scenes.picture import png     # Pillow yalniz burada gerekir

    said, note, best, top, start = subject(t, a, side), "", None, 0.0, time.monotonic()
    for attempt in range(1, DRAWS + 1):
        try:
            s = await _draw(conn, owner, said, note)
            image, points = await asyncio.to_thread(png, s), 0.0
            for _ in range(LOOKS):
                saw = await _ask(conn, owner, prompts.LOOK, said, image=image, timeout_s=120.0)
                if not (good := fits(saw)):
                    break
                points += saw["puan"]
        except (Unusable, BudgetExceeded):
            if best is None:
                raise
            break                          # eldeki gecerli cizim kaybolmasin
        log.info("sahne %s / %s deneme %d: %s, puan %s (%s; %s)", t.key, a.key, attempt,
                 "oldu" if good else "olmadi", points if good else saw.get("puan"), str(saw.get("gordugum"))[:120],
                 str(saw.get("kusur"))[:120])
        if good and points > top:
            best, top = s, points
        if top >= CLEAR or time.monotonic() - start > SPENT:
            break
        note = prompts.retry(str(saw.get("gordugum"))[:200], str(saw.get("kusur"))[:200])
    return best


async def one() -> str | None:
    """Siradaki sahneyi uretir. Donus: yeni durumu; sira bossa ya da gunluk tavan dolduysa None."""
    async with anon_tx() as conn:
        job = await (await conn.execute("SELECT * FROM core.scene_claim(%s)", (get_settings().scene_daily_max,))).fetchone()
        t = (catalog.get(job["type_key"]) or await catalog.fetch(conn, job["type_key"])) if job else None
    if job is None:
        return None
    a, body = actions.get(job["action_key"]), None
    try:
        async with owner_tx(job["owner_id"]) as conn:
            try:
                if t is None or a is None:
                    raise Unusable("tur ya da islem okunamadi")
                s = await make(conn, job["owner_id"], t, a, job["side"])
                body = s and s.model_dump(mode="json", exclude_none=True)
            except (Unusable, BudgetExceeded) as e:   # icerde: basarisiz cagrinin llm_calls kaydi da kalir
                log.warning("sahne uretilemedi (%s, %s): %s", job["type_key"], job["action_key"], e)
    except Exception:  # noqa: BLE001  sahne yarida kalmasin; tekrar denenir
        log.exception("sahne uretilemedi (%s, %s)", job["type_key"], job["action_key"])
    async with anon_tx() as conn:
        r = await (await conn.execute("SELECT core.scene_done(%s, %s, %s) AS st",
                                      (job["id"], Jsonb(body) if body else None, False))).fetchone()   # uc kez olmazsa SQL kapatir
    return r["st"]


async def run(limit: int = 12, parallel: int = 3) -> dict[str, int]:
    out: dict[str, int] = {}
    if get_provider().tier == 0 or get_settings().scene_daily_max <= 0:
        return out
    async with anon_tx() as conn:
        await catalog.refresh(conn)
        await actions.refresh(conn)
    left = limit

    async def lane() -> None:
        nonlocal left
        while left > 0:
            left -= 1
            if (st := await one()) is None:
                return
            out[st] = out.get(st, 0) + 1

    await asyncio.gather(*(lane() for _ in range(parallel)))
    return out


async def _main() -> int:
    try:
        print(json.dumps(await run()))
        return 0
    except Exception:  # noqa: BLE001
        log.exception("sahne gorevi basarisiz")
        return 1
    finally:
        await close_pool()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(asyncio.run(_main()))
