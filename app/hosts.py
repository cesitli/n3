"""Tek adres: www'li ve www'siz ad tarayici icin iki ayri sitedir, oturum cerezi birinden otekine gecmez. Sayfa,
N3_PUBLIC_BASE_URL'deki ada yonlendirilir; yoksa birinde dogrulanan uye otekinde misafir gorunur ve yeniden dogrulama istenir."""
from __future__ import annotations

from urllib.parse import urlsplit

from app.config import get_settings


def twin(host: str) -> str:
    return host[4:] if host.startswith("www.") else "www." + host


class OneHostMiddleware:
    """Yalniz sayfa acilislari (GET/HEAD). Acik sayfanin API ve dosya isteklerine dokunmaz."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD") \
                and not scope.get("path", "").startswith(("/v1/", "/static/", "/a2a", "/health", "/.well-known/")):
            base = urlsplit(get_settings().public_base_url)
            host = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"host"), "")
            if base.hostname and host.split(":")[0].lower() == twin(base.hostname):
                path = scope.get("raw_path") or scope["path"].encode()
                query = scope.get("query_string") or b""
                to = f"{base.scheme}://{base.netloc}".encode() + path.split(b"?")[0] + (b"?" + query if query else b"")
                await send({"type": "http.response.start", "status": 301,
                            "headers": [(b"location", to), (b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
                return
            raw = (scope.get("raw_path") or scope["path"].encode()).split(b"?")[0]
            if len(raw) > 1 and raw.endswith(b"/"):   # /samsun/elektrik/ -> /samsun/elektrik: kalici (301), arama motoru tek adresi tutar
                query = scope.get("query_string") or b""
                to = b"/" + raw.strip(b"/")   # bastaki cift bolu baska siteye gitmesin (//baska.com/)
                await send({"type": "http.response.start", "status": 301,
                            "headers": [(b"location", to + (b"?" + query if query else b"")), (b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
                return
        await self.app(scope, receive, send)
