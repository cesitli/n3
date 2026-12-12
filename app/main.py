"""N3 API giris noktasi.  Calistirma:  uvicorn app.main:app --host 127.0.0.1 --port 8000"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

import app.tools.dilim1  # noqa: F401  (araclari kayda alir)
from app.api.routes import router
from app.db.pool import close_pool, open_pool
from app.web import router as web_router
from app.web import static


@asynccontextmanager
async def lifespan(_: FastAPI):
    await open_pool()
    yield
    await close_pool()


app = FastAPI(title="N3 API", version="0.1.0", lifespan=lifespan)
app.include_router(router)
app.include_router(web_router)
app.mount("/static", static, name="static")
