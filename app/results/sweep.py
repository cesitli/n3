"""Sonuc onayi gece gorevi (056): suresi dolan istekler, hatirlatmalar, cevap suresi sonu, celiski zaman asimi.

  python -m app.results.sweep          # saatte bir (systemd timer / cron); tekrar calismasi zararsizdir

Ayni kayit icin ayni sonucu tekrar uretmez; hata sessizce yutulmaz: cikis kodu 1 olur.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys

from app.db.pool import anon_tx, close_pool

log = logging.getLogger("n3.results")


async def run(limit: int = 2000) -> dict:
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT core.result_sweep(%s) AS x", (limit,))
        out = (await cur.fetchone())["x"]
    from app.agent import bidding

    async with anon_tx() as conn:      # suresi dolan teklifli ilanlar (140)
        return {**out, "teklif_kapanan": await bidding.settle_due(conn)}


async def _main() -> int:
    try:
        print(json.dumps(await run(), ensure_ascii=False))
        return 0
    except Exception:  # noqa: BLE001
        log.exception("sonuc gorevi basarisiz")
        return 1
    finally:
        await close_pool()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(asyncio.run(_main()))
