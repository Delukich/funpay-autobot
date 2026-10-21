from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse

from app.api.drafts import router as drafts_router
from app.api.products import router as products_router
from app.api.publications import router as publications_router
from app.api.settings import router as settings_router


BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="FunPay AutoBot",
    description="Панель керування автоматизацією оголошень",
    version="0.1.0",
    
)

app.include_router(products_router)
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
        context={},
    )