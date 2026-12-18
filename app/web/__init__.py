"""Basit web arayuzu: sohbet sayfasi (/) ve esnafin teklif sayfasi (/q/{token}, tarayicidan acilinca).

Derleme adimi yok: duz HTML/CSS/JS, ayni kaynaktan sunulur. Sayfa yalniz mevcut API uclarini kullanir;
kart icerigi her zaman metin olarak (textContent) basilir, HTML olarak degil (Anayasa: dis icerik veridir).
"""
from __future__ import annotations

import html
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


SITE = "Çeşitli İlanlar"
DEFAULT_META = {
    "title": SITE,
    "description": "Ne halletmemi istersin? Bir cümle yaz; usta, alıcı veya satıcıdan teklifleri senin için toplayayım.",
}


def _meta_tags(meta: dict) -> str:
    """Baglanti onizlemesi (WhatsApp, Telegram, X): Open Graph etiketleri. Degerler metin olarak kacislanir."""
    def e(v: object) -> str:
        return html.escape(str(v)[:300], quote=True)

    tags = [f'<meta property="og:site_name" content="{e(SITE)}">',
            '<meta property="og:type" content="website">',
            '<meta property="og:locale" content="tr_TR">',
            f'<meta property="og:title" content="{e(meta["title"])}">',
            f'<meta property="og:description" content="{e(meta["description"])}">',
            f'<meta name="description" content="{e(meta["description"])}">',
            '<meta name="twitter:card" content="summary">']
    if meta.get("url"):
        tags.append(f'<meta property="og:url" content="{e(meta["url"])}">')
        tags.append(f'<link rel="canonical" href="{e(meta["url"])}">')
    return "\n".join(tags)


def page(name: str, extra: dict | None = None, meta: dict | None = None) -> HTMLResponse:
    """Sayfadaki JS/CSS adreslerine surum eklenir (?v=commit): guncellemeden sonra tarayici eski dosyayi kullanmaz.
    meta verilirse (yalniz index.html) baslik ve Open Graph etiketleri sayfaya sunucuda yazilir."""
    doc = _ASSET.sub(rf'\1?v={RUNNING_COMMIT}"', (STATIC_DIR / name).read_text(encoding="utf-8"))
    if meta is not None:
        m = {**DEFAULT_META, **meta}
        title = m["title"] if m["title"] == SITE else f"{m['title']} · {SITE}"
        doc = doc.replace(f"<title>{SITE}</title>",
                          f"<title>{html.escape(title)}</title>\n{_meta_tags(m)}", 1)
    return HTMLResponse(doc, headers={**PAGE_HEADERS, **(extra or {})})


def wants_html(accept: str | None) -> bool:
    """Tarayici gezinmesi (text/html) ise sayfa, fetch/curl ise JSON."""
    a = (accept or "").lower()
    return "text/html" in a and "application/json" not in a


@router.get("/", include_in_schema=False)
@router.get("/panelim", include_in_schema=False)
async def index() -> HTMLResponse:
    return page("index.html", meta={})


@router.get("/musteriler", include_in_schema=False)
@router.get("/musteriler/{customer_id}", include_in_schema=False)
async def customers_page(customer_id: str | None = None) -> HTMLResponse:
    """Musteri defteri (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/stok", include_in_schema=False)
async def stock_page() -> HTMLResponse:
    """Stok ve tedarik (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/izinler", include_in_schema=False)
async def leaves_page() -> HTMLResponse:
    """Izin ve calisma plani (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/yonetim", include_in_schema=False)
async def admin_page() -> HTMLResponse:
    """Platform yonetimi (yetkiyi sunucu denetler; sayfa yalniz kabuk)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/ekip/{member_id}", include_in_schema=False)
async def member_page(member_id: str) -> HTMLResponse:
    return page("index.html", meta={})


@router.get("/davet/{token}", include_in_schema=False)
async def invite_page(token: str) -> HTMLResponse:
    """Ekip daveti: adreste token var; onbellege alinmaz, aranmaz (sayfa token'i JSON ile sorar)."""
    return page("index.html", NO_STORE_PAGE, meta={})

# Esnaf sayfasi: adreste token var; onbellege alinmaz, aranmaz, yonlendiren bilgisi gitmez.
NO_STORE_PAGE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
