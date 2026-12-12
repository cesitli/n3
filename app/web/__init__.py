"""Basit web arayuzu: sohbet sayfasi (/) ve esnafin teklif sayfasi (/q/{token}, tarayicidan acilinca).

Derleme adimi yok: duz HTML/CSS/JS, ayni kaynaktan sunulur. Sayfa yalniz mevcut API uclarini kullanir;
kart icerigi her zaman metin olarak (textContent) basilir, HTML olarak degil (Anayasa: dis icerik veridir).
"""
from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).parent / "static"

# Satir ici betik/stil yok; yalniz ayni kaynak.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
PAGE_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}

router = APIRouter()


class _Static(StaticFiles):
    """JS/CSS her acilista sunucuya sorulur (ETag ile ucuz); guncellemeden sonra eski dosya kalmaz."""

    def file_response(self, *args, **kwargs):
        r = super().file_response(*args, **kwargs)
        r.headers["Cache-Control"] = "no-cache"
        return r


static = _Static(directory=STATIC_DIR)
_ASSET = re.compile(r'(/static/([A-Za-z0-9_.-]+\.(?:js|css)))"')


@lru_cache
def _html(name: str) -> str:
    """Sayfadaki /static/x.js baglantilarina icerik ozeti ekler (?v=...): yeni surumde tarayici
    eski dosyayi onbellekten kullanamaz. Surec basina bir kez hesaplanir (yeniden baslatma yeterli)."""
    html = (STATIC_DIR / name).read_text(encoding="utf-8")

    def ver(m: re.Match) -> str:
        f = STATIC_DIR / m.group(2)
        v = hashlib.sha256(f.read_bytes()).hexdigest()[:10] if f.is_file() else "0"
        return f'{m.group(1)}?v={v}"'

    return _ASSET.sub(ver, html)


def page(name: str, extra: dict | None = None) -> HTMLResponse:
    return HTMLResponse(_html(name), headers={**PAGE_HEADERS, **(extra or {})})


def wants_html(accept: str | None) -> bool:
    """Tarayici gezinmesi (text/html) ise sayfa, fetch/curl ise JSON."""
    a = (accept or "").lower()
    return "text/html" in a and "application/json" not in a


@router.get("/", include_in_schema=False)
async def index() -> HTMLResponse:
    return page("index.html")

# Esnaf sayfasi: adreste token var; onbellege alinmaz, aranmaz, yonlendiren bilgisi gitmez.
NO_STORE_PAGE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
