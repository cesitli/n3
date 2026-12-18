"""Basit surec-ici hiz siniri (kayan pencere).

UYARI: Birden cok uvicorn isci/sunucuda paylasilmaz. Canlida paylasimli
sinirlayici (PostgreSQL tablosu veya ters vekil sunucu) gerekir.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

_hits: dict[tuple[str, str], deque] = defaultdict(deque)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def check(bucket: str, key: str, per_minute: int, window_s: int = 60) -> None:
    """window_s icinde en cok per_minute istek (adi tarihsel; pencere degistirilebilir)."""
    now = time.monotonic()
    q = _hits[(bucket, key)]
    while q and now - q[0] > window_s:
        q.popleft()
    if len(q) >= per_minute:
        raise HTTPException(429, "Çok fazla istek. Lütfen biraz sonra tekrar deneyin.")
    q.append(now)


def reset() -> None:
    _hits.clear()
