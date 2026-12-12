"""Sunucuda model baglantisini dener:  python -m app.llm.check

Veritabanina yazmaz. .env'deki saglayiciya kucuk bir istek atar ve sonucu yazar.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

from app.config import get_settings
from app.llm.base import LLMError
from app.llm.client import get_provider


async def main() -> int:
    s = get_settings()
    print(f"N3_LLM_PROVIDER = {s.llm_provider}")
    if s.llm_provider == "fake":
        print("UYARI: yapay zeka KAPALI (kural tabanli). .env icinde N3_LLM_PROVIDER=deepseek yapin.")
        return 1
    try:
        p = get_provider()
        t0 = time.monotonic()
        r = await p.complete_json('YALNIZCA {"ok": true, "selam": "<kisa Turkce selam>"} JSON dondur.',
                                  "merhaba", purpose="check")
    except LLMError as e:
        print(f"HATA: {e}")
        return 2
    ms = int((time.monotonic() - t0) * 1000)
    try:
        data = json.loads(r.text)
    except ValueError:
        print(f"HATA: JSON degil: {r.text[:200]!r}")
        return 3
    print(f"TAMAM: model={r.model} sure={ms}ms token={r.input_tokens}/{r.output_tokens} cevap={data}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
