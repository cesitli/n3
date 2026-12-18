"""N3 API giris noktasi.  Calistirma:  uvicorn app.main:app --host 127.0.0.1 --port 8000"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

import app.tools.booking  # noqa: F401  (randevu araclari)
import app.tools.dilim1  # noqa: F401  (araclari kayda alir)
from app.api.routes import router
from app.db.pool import close_pool, open_pool
from app.llm.client import get_provider
from app.web import router as web_router
from app.web import static


# Uygulama gunlukleri (n3.*) systemd/journalctl'de gorunsun
_log = logging.getLogger("n3")
if not _log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.INFO)
    _log.propagate = False


@asynccontextmanager
async def lifespan(_: FastAPI):
    get_provider()  # baslangicta hangi saglayicinin calistigini gunluge yazar
    await open_pool()
    yield
    await close_pool()


app = FastAPI(title="N3 API", version="0.1.0", lifespan=lifespan)
app.include_router(router)
app.include_router(web_router)
app.mount("/static", static, name="static")
