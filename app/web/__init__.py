"""Basit web arayuzu: sohbet sayfasi (/) ve esnafin teklif sayfasi (/q/{token}, tarayicidan acilinca).

Derleme adimi yok: duz HTML/CSS/JS, ayni kaynaktan sunulur. Sayfa yalniz mevcut API uclarini kullanir;
kart icerigi her zaman metin olarak (textContent) basilir, HTML olarak degil (Anayasa: dis icerik veridir).
"""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.version import RUNNING_COMMIT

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
static = StaticFiles(directory=STATIC_DIR)


_ASSET = re.compile(r'((?:src|href)="/static/[\w.-]+\.(?:js|css))"')


def page(name: str, extra: dict | None = None) -> HTMLResponse:
    """Sayfadaki JS/CSS adreslerine surum eklenir (?v=commit): guncellemeden sonra tarayici eski dosyayi kullanmaz."""
    html = _ASSET.sub(rf'\1?v={RUNNING_COMMIT}"', (STATIC_DIR / name).read_text(encoding="utf-8"))
    return HTMLResponse(html, headers={**PAGE_HEADERS, **(extra or {})})


def wants_html(accept: str | None) -> bool:
    """Tarayici gezinmesi (text/html) ise sayfa, fetch/curl ise JSON."""
    a = (accept or "").lower()
    return "text/html" in a and "application/json" not in a


@router.get("/", include_in_schema=False)
async def index() -> HTMLResponse:
    return page("index.html")

# Esnaf sayfasi: adreste token var; onbellege alinmaz, aranmaz, yonlendiren bilgisi gitmez.
NO_STORE_PAGE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
