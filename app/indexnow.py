"""IndexNow (Anayasa 13.13): aramaya acik sayfa yayinlaninca, degisince ya da kalkinca Bing ve Yandex'e bildirilir.

Google IndexNow kullanmaz; onun icin site haritasi ve site ici baglantilar yeterlidir. Bildirim yalniz adres tasir
(kimlik, metin ya da kisisel veri yok); anahtar kapaliysa ya da adres yerel gelistirme adresiyse hicbir sey gonderilmez.
Gonderim istegi bekletmez: arka planda bir kez denenir, hata yalniz gunluge yazilir.
"""
from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlparse

import httpx

from app.config import get_settings

log = logging.getLogger("n3.indexnow")
ENDPOINT = "https://api.indexnow.org/indexnow"
KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,128}$")
_tasks: set[asyncio.Task] = set()


def key() -> str | None:
    k = get_settings().indexnow_key.strip()
    return k if KEY_RE.match(k) else None


def payload(urls: list[str]) -> dict | None:
    """Gonderilecek govde; kapaliysa, adres yerelse ya da site disi adres varsa None."""
    k = key()
    base = get_settings().public_base_url.rstrip("/")
    host = urlparse(base).hostname or ""
    if not k or not base.startswith("https://") or host in ("localhost", "127.0.0.1", "test"):
        return None
    urls = [u for u in dict.fromkeys(urls) if u.startswith(base + "/")][:1000]
    if not urls:
        return None
    return {"host": host, "key": k, "keyLocation": f"{base}/{k}.txt", "urlList": urls}


async def _send(body: dict) -> None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(ENDPOINT, json=body)
        if r.status_code >= 300:
            log.warning("indexnow: %s (%d adres)", r.status_code, len(body["urlList"]))
    except httpx.HTTPError as e:
        log.warning("indexnow: gonderilemedi (%s)", e.__class__.__name__)


def notify(urls: list[str]) -> None:
    """Arka planda bildir (istek beklemez)."""
    body = payload(urls)
    if body is None:
        return
    try:
        t = asyncio.get_running_loop().create_task(_send(body))
    except RuntimeError:
        return
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
