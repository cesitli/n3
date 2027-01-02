"""N3 API giris noktasi.  Calistirma:  uvicorn app.main:app --host 127.0.0.1 --port 8000"""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

import app.tools.booking  # noqa: F401  (randevu araclari)
import app.tools.dilim1  # noqa: F401  (araclari kayda alir)
from app import actions, catalog, shares, signals
from app.api.routes import router, tail_router
from app.attribution import LandingMiddleware
from app.db.pool import ConcurrentChange, ShareNeeded, anon_tx, close_pool, open_pool
from app.hosts import OneHostMiddleware
from app.llm.client import get_provider
from app.web import router as web_router
from app.web import FirstJobsMiddleware, not_found, static, wants_html

# Uygulama gunlukleri (n3.*) systemd/journalctl'de gorunsun
_log = logging.getLogger("n3")
if not _log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.INFO)
    _log.propagate = False


async def _load_catalog() -> None:
    try:
        async with anon_tx() as conn:
            c = await catalog.refresh(conn)
        _log.info("katalog: %s (%d tür, %d işletme türü)", c.source, len(c.types), len(c.business))
    except Exception:  # noqa: BLE001  katalog okunamazsa son kopya (ya da tohum) ile devam
        _log.exception("katalog yuklenemedi")
    try:
        async with anon_tx() as conn:
            a = await actions.refresh(conn)
        _log.info("islem sozlugu: %s (%d islem, %d talep yolu)", a.source, len(a.items), len(actions.routes()))
    except Exception:  # noqa: BLE001  okunamazsa onceki kopya (ya da tohum) ile devam
        _log.exception("islem sozlugu yuklenemedi")
    try:
        async with anon_tx() as conn:
            n = await signals.refresh(conn)
        _log.info("on suzgec: %d etkin sinyal", n)
    except Exception:  # noqa: BLE001  okunamazsa onceki kopya ile devam
        _log.exception("on suzgec sinyalleri yuklenemedi")


async def _catalog_loop() -> None:
    """Onaylanan yeni turler yeniden baslatmadan en gec REFRESH_SECONDS icinde devreye girer."""
    from app.agent import shelf
    await shelf.warm()      # satistaki turler: acilisi bekletmez, ilk sohbet de beklemez
    while True:
        await asyncio.sleep(catalog.REFRESH_SECONDS)
        await _load_catalog()


async def _bidding_loop() -> None:
    """Teklif suresi dolan ilanlar (140) en gec bir dakikada sonucla kapanir; birden cok isci ayni isi iki kez yapmaz."""
    from app.agent import bidding
    from app.db.pool import anon_tx

    while True:
        await asyncio.sleep(60)
        try:
            async with anon_tx() as conn:
                await bidding.settle_due(conn)
        except Exception:  # noqa: BLE001  veritabani yoksa bir sonraki turda
            _log.exception("suresi dolan teklifler kapatilamadi")


async def _push_loop() -> None:
    """Site kapaliyken bildirim (142): yeni haberi olan cihazlar durtulur."""
    from app import push

    await push.loop()


@asynccontextmanager
async def lifespan(_: FastAPI):
    get_provider()  # baslangicta hangi saglayicinin calistigini gunluge yazar
    await open_pool()
    from app.config import get_settings
    _log.info("hiz siniri sayaci: %s%s", get_settings().rate_backend,
              "" if get_settings().rate_backend == "db" else " (yalniz tek isci icin; cok iscide N3_RATE_BACKEND=db)")
    await _load_catalog()
    tasks = [asyncio.create_task(_catalog_loop()), asyncio.create_task(_bidding_loop()), asyncio.create_task(_push_loop())]
    yield
    for t in tasks:
        t.cancel()
    await close_pool()


# API belgesi (/docs, /redoc, /openapi.json) herkese acik degil; semaya kodda app.openapi() ile bakilir.
app = FastAPI(title="N3 API", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(FirstJobsMiddleware)   # sayfa acilirken sol taraftaki is listesi bekletilmez
app.add_middleware(LandingMiddleware)   # kampanya inisleri: anonim sayac + izinliyse kaynak cerezi (056)
app.add_middleware(OneHostMiddleware)   # www'li ve www'siz ad tek adreste birlesir (oturum bolunmesin)


@app.exception_handler(ConcurrentChange)
async def _concurrent_change(_: Request, __: ConcurrentChange) -> JSONResponse:
    # Model cevap verirken ayni is baska bir istekle (cift tiklama, ikinci sekme) degisti: eski kopya yazilmaz
    return JSONResponse({"detail": "Bu iş az önce güncellendi. Sayfayı yenileyip tekrar dene."}, status_code=409,
                        headers={"Cache-Control": "no-store"})


@app.exception_handler(ShareNeeded)
async def _share_needed(_: Request, e: ShareNeeded) -> JSONResponse:
    """Islem ucreti (150): ekran tutari gosterip onay alir, ayni istegi X-N3-Share basligiyla yineler. Hangi adim oldugu onemsizdir."""
    return JSONResponse(shares.need(e), status_code=402 if e.mine else 409,
                        headers={"Cache-Control": "no-store", **({"X-N3-Need": "share"} if e.mine else {})})


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
    """Olmayan adres tarayicida JSON degil sayfa gosterir. Uclarin kendi 404 cumlesi (detail) JSON kalir."""
    if exc.status_code == 404 and exc.detail == "Not Found" and request.method in ("GET", "HEAD") \
            and not request.url.path.startswith(("/v1/", "/static/")) and wants_html(request.headers.get("accept")):
        return not_found()
    return await http_exception_handler(request, exc)


app.include_router(router)
app.include_router(web_router)
app.mount("/static", static, name="static")
app.include_router(tail_router)   # /{il}/{tur}: en sonda, /static dahil hicbir adresi ezmez
