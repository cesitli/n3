"""Onayli ekranlarin tarayici testleri: gercek sunucu, gercek veritabani, gercek Chromium (docs/Onayli-Ekranlar.md).

Calistirma: scripts/kontrol.sh (veritabanini da kurar) ya da
  N3_TEST_ADMIN_URL=postgresql://... pytest tests/ekran
Model cagrilmaz (N3_LLM_PROVIDER=fake); disariya istek gitmez. N3_EKRAN_KAYIT=<klasor> verilirse ekran goruntuleri oraya yazilir.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ADMIN = os.environ.get("N3_TEST_ADMIN_URL")
PW = os.environ.get("N3_TEST_API_PASSWORD", "n3_test_pw")
ROOT = Path(__file__).resolve().parents[2]
SHOTS = os.environ.get("N3_EKRAN_KAYIT")
NOTICE = re.search(r'NOTICE_VERSION = "(\w+)"', (ROOT / "app/web/static/chat.js").read_text(encoding="utf-8")).group(1)
SIZES = {"bilgisayar": {"viewport": {"width": 1280, "height": 800}},
         "telefon": {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}}


def pytest_collection_modifyitems(items):
    here = [i for i in items if Path(i.fspath).parent == Path(__file__).parent and "sayfa" in getattr(i, "fixturenames", ())]
    if not here:
        return
    why = None if ADMIN else "N3_TEST_ADMIN_URL tanimli degil"
    if not why:
        try:
            import playwright  # noqa: F401
        except ImportError:
            why = "playwright kurulu degil: pip install -e '.[dev,ekran]' && playwright install chromium"
    if why:
        for i in here:
            i.add_marker(pytest.mark.skip(reason=why))


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    """Uygulamanin kendisi (uvicorn), bos bir kapida."""
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='n3_api') THEN
                       CREATE ROLE n3_api LOGIN IN ROLE n3_app; END IF; END $$""")
        c.execute(psycopg.sql.SQL("ALTER ROLE n3_api PASSWORD {}").format(psycopg.sql.Literal(PW)))
        c.execute("""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='n3_pay') THEN
                       CREATE ROLE n3_pay LOGIN IN ROLE n3_payments; END IF; END $$""")
        c.execute(psycopg.sql.SQL("ALTER ROLE n3_pay PASSWORD {}").format(psycopg.sql.Literal(PW)))
    p = conninfo_to_dict(ADMIN)
    host = p.get("host") or "127.0.0.1"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    db = {"host": "127.0.0.1" if host.startswith("/") else host, "port": p.get("port") or "5432", "dbname": p["dbname"], "password": PW}
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("N3_")},
           "N3_DATABASE_URL": make_conninfo(**db, user="n3_api"),
           # Kartla odeme: deneme kurulusu (para cekilmez); bildirim yolu gercekle ayni
           "N3_PAYMENTS_DATABASE_URL": make_conninfo(**db, user="n3_pay"), "N3_PSP": "fake", "N3_PSP_FAKE_SECRET": "f" * 48,
           "N3_HMAC_KEY": "t" * 64, "N3_LLM_PROVIDER": "fake", "N3_PUBLIC_BASE_URL": url, "N3_COOKIE_SECURE": "false",
           "N3_DEV_ALLOW_UNVERIFIED_L2": "true", "N3_RATE_GUEST_PER_MIN": "10000", "N3_RATE_LINK_PER_MIN": "10000",
           "N3_RATE_CHAT_PER_MIN": "10000", "N3_RATE_IMAGE_PER_MIN": "10000"}
    log = tmp_path_factory.mktemp("sunucu") / "sunucu.log"
    with log.open("wb") as out:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "tests.ekran.sunucu:app", "--host", "127.0.0.1", "--port", str(port),
                                 "--log-level", "warning"], cwd=ROOT, env=env, stdout=out, stderr=out)
    try:
        for _ in range(150):
            try:
                if httpx.get(url + "/", timeout=2, trust_env=False).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if proc.poll() is not None:
                pytest.fail("Sunucu acilmadi:\n" + log.read_text(encoding="utf-8")[-3000:])
            time.sleep(0.2)
        else:
            pytest.fail("Sunucu 30 saniyede acilmadi:\n" + log.read_text(encoding="utf-8")[-3000:])
        yield url
    finally:
        proc.terminate()
        proc.wait(10)


@dataclass
class Ekran:
    """Bir ziyaretci: tarayici sayfasi (page) ve ayni oturumla API (api)."""
    page: object
    api: httpx.AsyncClient
    size: str
    name: str
    errors: list[str] = field(default_factory=list)
    n: int = 0

    async def open(self, path: str):
        await self.page.goto(str(self.api.base_url).rstrip("/") + path, wait_until="networkidle")
        return self.page

    async def shot(self, tag: str = "", page=None) -> None:
        if SHOTS:
            self.n += 1
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            await (page or self.page).screenshot(path=str(Path(SHOTS) / f"{self.name}-{self.n}{'-' + tag if tag else ''}.png"))

    async def guest(self) -> None:
        """Aydinlatma metnini okumus misafir: API'nin oturumu tarayiciya gecer."""
        if not self.api.cookies.get("n3_oturum"):
            r = await self.api.post("/v1/session/guest", json={"privacy_notice_ack": True, "notice_version": NOTICE})
            assert r.status_code == 200, r.text
        await self.page.context.add_cookies([{"name": "n3_oturum", "value": self.api.cookies["n3_oturum"], "url": str(self.api.base_url)}])
        await self.page.context.add_init_script(f"try {{ localStorage.setItem('n3_notice', '{NOTICE}') }} catch (_) {{}}")


@pytest.fixture(params=list(SIZES))
async def sayfa(request, site):
    """Her test telefon ve bilgisayar boyutunda ayri kosar. Konsol hatasi, betik hatasi ya da sunucu hatasi testi dusurur."""
    from playwright.async_api import async_playwright

    async with async_playwright() as p, httpx.AsyncClient(base_url=site, timeout=30, trust_env=False) as api:
        browser = await p.chromium.launch(executable_path=os.environ.get("N3_CHROMIUM") or None)
        ctx = await browser.new_context(locale="tr-TR", timezone_id="Europe/Istanbul", service_workers="block",
                                        reduced_motion="reduce", **SIZES[request.param])
        await ctx.route(lambda u: not u.startswith((site, "data:", "blob:")), lambda r: r.abort())
        page = await ctx.new_page()
        page.set_default_timeout(8000)
        e = Ekran(page, api, request.param, re.sub(r"\W+", "-", request.node.name).strip("-"))
        page.on("pageerror", lambda x: e.errors.append(f"betik hatasi: {x}"))
        page.on("response", lambda r: e.errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
        try:
            yield e
            await e.shot("son")
        finally:
            await browser.close()
    assert not e.errors, "Sayfada hata: " + "; ".join(e.errors[:5])
