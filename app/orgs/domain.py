"""Alan adi dogrulamasi (042): kurum kendi sitesine bir satir koyar, sistem o satiri gorur.

Adres sabittir: https://<alan-adi>/.well-known/cesitliilanlar-dogrulama.txt. Disaridan gelen yalniz "satir var mi"
sorusunun cevabidir; icerik kullaniciya donmez, saklanmaz, modele gitmez (dis icerik veridir).

Sunucu tarafli istek sahtekarligina karsi: yalniz https ve 443, yonlendirme izlenmez, ad cozumlenen her adres
genel (internete acik) olmali, cevap en cok 2 KB okunur, 5 saniyede kesilir.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket

import httpx

PATH = "/.well-known/cesitliilanlar-dogrulama.txt"
MAX_BYTES = 2048
TIMEOUT_S = 5.0


def proof_url(domain: str) -> str:
    return f"https://{domain}{PATH}"


async def _public_host(domain: str) -> bool:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    addrs = {i[4][0] for i in infos}
    try:
        return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)
    except ValueError:
        return False


async def proof_found(domain: str, proof: str) -> bool:
    """Sitedeki dosyada dogrulama satiri var mi. Ag hatasi, yonlendirme ya da 200 disi cevap: yok."""
    if not await _public_host(domain):
        return False
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=TIMEOUT_S,
                                     headers={"User-Agent": "cesitliilanlar-dogrulama/1"}) as c, \
                c.stream("GET", proof_url(domain)) as r:
            if r.status_code != 200:
                return False
            buf = b""
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) >= MAX_BYTES:
                    break
    except (httpx.HTTPError, OSError, UnicodeError):
        return False
    text = buf[:MAX_BYTES].decode("utf-8", errors="ignore")
    return any(line.strip() == proof for line in text.splitlines())
