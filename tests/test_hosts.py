"""www'li ve www'siz ad tek adreste birlesir: oturum cerezi bolunmez (app/hosts.py)."""
import httpx
import pytest

from app.config import get_settings
from app.hosts import OneHostMiddleware


async def _iste(monkeypatch, taban, url, method="GET"):
    monkeypatch.setenv("N3_PUBLIC_BASE_URL", taban)
    get_settings.cache_clear()

    async def ic(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ic"})
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=OneHostMiddleware(ic))) as c:
            return await c.request(method, url)
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("taban,url,hedef", [
    ("https://ornek.com", "https://www.ornek.com/is/1?a=b%20c", "https://ornek.com/is/1?a=b%20c"),
    ("https://ornek.com", "https://WWW.ornek.com/", "https://ornek.com/"),
    ("https://www.ornek.com", "https://ornek.com/%C4%B1l", "https://www.ornek.com/%C4%B1l"),
    ("https://ornek.com", "https://www.ornek.com//baska.com", "https://ornek.com//baska.com"),
])
async def test_page_moves_to_one_host(monkeypatch, taban, url, hedef):
    r = await _iste(monkeypatch, taban, url)
    assert r.status_code == 301 and r.headers["location"] == hedef


@pytest.mark.parametrize("url,method", [
    ("https://ornek.com/", "GET"), ("https://baska.com/", "GET"), ("http://127.0.0.1:8000/", "GET"),
    ("https://www.ornek.com/v1/jobs", "GET"), ("https://www.ornek.com/static/chat.js", "GET"), ("https://www.ornek.com/q/x", "POST"),
])
async def test_other_requests_pass(monkeypatch, url, method):
    assert (await _iste(monkeypatch, "https://ornek.com", url, method)).status_code == 200


@pytest.mark.parametrize("url,hedef", [
    ("https://ornek.com/samsun/elektrik/", "/samsun/elektrik"),
    ("https://ornek.com/samsun/?a=1", "/samsun?a=1"),
    ("https://ornek.com//baska.com/", "/baska.com"),
])
async def test_trailing_slash_moves_permanently(monkeypatch, url, hedef):
    """Sondaki bolu kalici yonlenir (307 degil 301): arama motoru iki adresi ayri sayfa saymaz."""
    r = await _iste(monkeypatch, "https://ornek.com", url)
    assert r.status_code == 301 and r.headers["location"] == hedef


async def test_trailing_slash_on_twin_host_is_one_hop(monkeypatch):
    r = await _iste(monkeypatch, "https://ornek.com", "https://www.ornek.com/samsun/")
    assert r.status_code == 301 and r.headers["location"].startswith("https://ornek.com/")
