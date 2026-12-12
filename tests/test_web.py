"""Web arayuzu: sayfalar ve statik dosyalar (veritabani gerekmez)."""
import httpx
import pytest

from app.main import app


@pytest.fixture
async def cl():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
        yield c


async def test_index_page(cl):
    r = await cl.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "/static/chat.js" in r.text


@pytest.mark.parametrize("name", ["style.css", "cards.js", "chat.js", "esnaf.js"])
async def test_static(cl, name):
    r = await cl.get(f"/static/{name}")
    assert r.status_code == 200 and r.content


async def test_provider_link_html_for_browser(cl):
    # Tarayici gezinmesi: sayfa doner, token tuketilmez ve veritabanina gidilmez.
    r = await cl.get("/q/abc", headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    assert r.status_code == 200
    assert "/static/esnaf.js" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"


def test_no_inline_script():
    from app.web import STATIC_DIR
    for f in STATIC_DIR.glob("*.html"):
        s = f.read_text(encoding="utf-8")
        assert "<script>" not in s and "onclick=" not in s and "style=" not in s, f.name


async def test_assets_are_versioned_and_revalidated(cl):
    # Guncellemeden sonra tarayici eski JS'i kullanmasin (eski chat.js + yeni API = hata)
    r = await cl.get("/")
    import re
    assert re.search(r'/static/chat\.js\?v=[0-9a-f]{10}"', r.text)
    assert re.search(r'/static/style\.css\?v=[0-9a-f]{10}"', r.text)
    r = await cl.get("/static/chat.js?v=abc")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
