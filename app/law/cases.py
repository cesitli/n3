"""Emsal kararlar: Yargitay'in herkese acik karar aramasi (karararama.yargitay.gov.tr) soruldugu anda okunur.

10 milyondan cok karar vardir; hepsi indirilmez, o soruya uyan birkaci okunur ve bir gun bellekte tutulur. Kararlardaki adlari
Yargitay zaten kapatir. Disariya yalniz konunun sozcukleri gider: kisinin cumlesi, adi ve iletisim bilgisi gitmez.
Site cevap vermezse ya da dogrulama (captcha) isterse zorlanmaz; cevap kanun maddesiyle verilir, karara ulasilamadigi soylenir.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time

import httpx

from app.config import get_settings
from app.llm.redact import redact

log = logging.getLogger("n3.law")
SHOWN, CHARS, KEEP_S, CACHED = 3, 1500, 86400, 500
_cache: dict[str, tuple[float, list[dict]]] = {}


def _plain(page: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(style|script).*?</\1>", " ", page or "")))
    return re.sub(r"\s+", " ", t).strip()


def _date(iso: str) -> str:
    return ".".join(reversed(str(iso or "")[:10].split("-")))


async def _get(c: httpx.AsyncClient, path: str, **params) -> dict:
    r = await c.get(path, params=params)
    r.raise_for_status()
    d = r.json()
    if not isinstance(d, dict) or d.get("error"):
        raise ValueError(str(d.get("error") if isinstance(d, dict) else "bicim")[:80])
    return d


async def search(ask: str, client: httpx.AsyncClient | None = None) -> list[dict] | None:
    """Konuya uyan kararlar; None: aramaya ulasilamadi."""
    s = get_settings()
    q = " ".join(re.sub(r"[^\w\s\"-]", " ", redact(ask)).split())[:120]
    if not s.case_law_url or len(q) < 3:
        return None
    if (hit := _cache.get(q)) and time.monotonic() - hit[0] < KEEP_S:
        return hit[1]
    own = client or httpx.AsyncClient(base_url=s.case_law_url, timeout=s.case_law_timeout_s, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    try:
        rows = (await _get(own, "/kararlar", searchText=q, page=0, size=SHOWN)).get("content") or []
        full = await asyncio.gather(*(_get(own, f"/kararlar/karar/{x['id']}") for x in rows[:SHOWN]), return_exceptions=True)
    except (httpx.HTTPError, ValueError, KeyError) as e:
        log.warning("emsal karar okunamadi: %s", type(e).__name__)
        return None
    finally:
        if client is None:
            await own.aclose()
    out = []
    for x, f in zip(rows, full, strict=False):
        text = _plain(f.get("kvtcontent", "")) if isinstance(f, dict) else _plain(x.get("snippet", ""))
        daire = re.sub(r"^\(Kapatılan\)\s*", "", x.get("daireAdi") or "Yargıtay")
        out.append({"karar": f"{daire}, {x.get('dosyaYil')}/{x.get('dosyaSira')} E., "
                             f"{x.get('kararYil')}/{x.get('kararSira')} K.", "tarih": _date(x.get("kararTarihi")),
                    "konu": x.get("davaTuruTitle"), "sonuc": x.get("ustKararTuruTitle"),
                    "metin": text if len(text) <= CHARS else text[:500] + " ... " + text[-(CHARS - 500):]})
    if len(_cache) >= CACHED:
        _cache.pop(next(iter(_cache)))
    _cache[q] = (time.monotonic(), out)
    return out
