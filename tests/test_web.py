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


@pytest.mark.parametrize("name", ["style.css", "cards.js", "flow.js", "chat.js", "esnaf.js"])
async def test_static(cl, name):
    r = await cl.get(f"/static/{name}")
    assert r.status_code == 200 and r.content


async def test_only_window_pages_can_be_framed_and_only_by_us(cl):
    """Islem penceresi (flow.js) ana ekrani ve is sayfasini kendi sayfamizin icinde acar; digerleri cercevelenemez."""
    csp = (await cl.get("/")).headers["content-security-policy"]
    assert "frame-ancestors 'self'" in csp and "script-src 'self'" in csp
    for path in ("/panelim", "/kredim", "/izinler", "/yonetim"):
        assert "frame-ancestors 'none'" in (await cl.get(path)).headers["content-security-policy"], path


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
