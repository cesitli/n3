"""Hiz siniri (kayan pencere).

Iki katman:
- Surec ici sayac: her zaman calisir, ucuzdur; tek isci icin tek basina yeterlidir.
- Paylasimli sayac (N3_RATE_BACKEND=db, 053_rate_limits.sql): birden cok uvicorn iscisi ya da sunucu varken
  sinir isci sayisi kadar gevsemesin diye sayac PostgreSQL'de tutulur. Anahtar SHA-256 ile ozetlenir (IP, numara
  ozeti, hesap kimligi acik tutulmaz). Veritabanina ulasilamazsa istek surec ici sinirla devam eder (site durmaz),
  hata gunluge yazilir.
"""
from __future__ import annotations

import hashlib
import logging
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

from app.config import get_settings

log = logging.getLogger("n3.ratelimit")
_hits: dict[tuple[str, str], deque] = defaultdict(deque)
TOO_MANY = "Çok fazla istek. Lütfen biraz sonra tekrar deneyin."


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _local(bucket: str, key: str, limit: int, window_s: int) -> bool:
    now = time.monotonic()
    q = _hits[(bucket, key)]
    while q and now - q[0] > window_s:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


async def _shared(bucket: str, key: str, limit: int, window_s: int) -> bool:
    from app.db.pool import anon_tx   # dongusel ice aktarmayi onler

    digest = hashlib.sha256(f"{bucket}\x00{key}".encode()).digest()
    try:
        async with anon_tx() as conn:
            cur = await conn.execute("SELECT core.rate_hit(%s, %s, %s, %s) AS ok", (bucket, digest, limit, window_s))
            return bool((await cur.fetchone())["ok"])
    except Exception:  # noqa: BLE001  sayac yazilamadi: surec ici sinir gecerli kalir
        log.exception("paylasimli hiz siniri okunamadi (%s)", bucket)
        return True


async def allow(bucket: str, key: str, limit: int, window_s: int = 60) -> bool:
    """window_s icinde en cok limit istek. limit <= 0: sinirsiz."""
    if limit <= 0:
        return True
    if not _local(bucket, key, limit, window_s):
        return False
    if get_settings().rate_backend == "db":
        return await _shared(bucket, key, limit, window_s)
    return True


async def check(bucket: str, key: str, per_minute: int, window_s: int = 60) -> None:
    """window_s icinde en cok per_minute istek (adi tarihsel; pencere degistirilebilir); asilirsa HTTP 429."""
    if not await allow(bucket, key, per_minute, window_s):
        raise HTTPException(429, TOO_MANY)


def reset() -> None:
    """Testler icin: surec ici sayaclari bosaltir (paylasimli sayac penceresiyle kendiliginden duser)."""
    _hits.clear()
