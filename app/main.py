from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse

from app.api.categories import router as categories_router
from app.api.drafts import router as drafts_router
from app.api.products import router as products_router
from app.api.publications import router as publications_router
from app.api.settings import router as settings_router

import asyncio
from contextlib import asynccontextmanager

from app.core.config import settings
from app.jobs.runner import publication_worker_loop

@asynccontextmanager
async def lifespan(app: FastAPI):
    worker_task = None

    if settings.PUBLICATION_WORKER_ENABLED:
        worker_task = asyncio.create_task(
            publication_worker_loop(),
            name="publication-worker",
        )

    try:
        yield
    finally:
        if worker_task is not None:
            worker_task.cancel()

            try:
                await worker_task
            except asyncio.CancelledError:
                pass

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="FunPay AutoBot",
    description="Панель керування автоматизацією оголошень",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(products_router)
app.include_router(categories_router)
app.include_router(settings_router)
app.include_router(drafts_router)
app.include_router(publications_router)

app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static",
)

templates = Jinja2Templates(directory=BASE_DIR / "templates")


@app.get("/")
async def dashboard(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "title": "FunPay AutoBot",
            "status": "Працює",
            "version": "0.1.0",
        },
    )


@app.get("/health")
async def health():
    return {"status": "ok", "app": "FunPay AutoBot"}


@app.get("/products", response_class=HTMLResponse)
async def products_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="products.html",
        context={"title": "Товари — FunPay AutoBot"},
    )

@app.get("/drafts")
async def drafts_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="drafts.html",
        context={"title": "Чернетки — FunPay AutoBot"},
    )

@app.get("/publications", include_in_schema=False)
def publications_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="publications.html",
        context={"worker_enabled": settings.PUBLICATION_WORKER_ENABLED},
    )


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={"title": "\u041d\u0430\u043b\u0430\u0448\u0442\u0443\u0432\u0430\u043d\u043d\u044f \u2014 FunPay AutoBot"},
    )
