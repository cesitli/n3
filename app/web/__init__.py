"""Basit web arayuzu: sohbet sayfasi (/) ve esnafin teklif sayfasi (/q/{token}, tarayicidan acilinca).

Derleme adimi yok: duz HTML/CSS/JS, ayni kaynaktan sunulur. Sayfa yalniz mevcut API uclarini kullanir;
kart icerigi her zaman metin olarak (textContent) basilir, HTML olarak degil (Anayasa: dis icerik veridir).
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse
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
static = StaticFiles(directory=STATIC_DIR)


def page(name: str, extra: dict | None = None) -> FileResponse:
    return FileResponse(STATIC_DIR / name, media_type="text/html; charset=utf-8",
                        headers={**PAGE_HEADERS, **(extra or {})})


def wants_html(accept: str | None) -> bool:
    """Tarayici gezinmesi (text/html) ise sayfa, fetch/curl ise JSON."""
    a = (accept or "").lower()
    return "text/html" in a and "application/json" not in a


@router.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return page("index.html")

# Esnaf sayfasi: adreste token var; onbellege alinmaz, aranmaz, yonlendiren bilgisi gitmez.
NO_STORE_PAGE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
