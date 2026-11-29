import asyncio
from ipaddress import ip_address
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from app.api.auto_copy import router as auto_copy_router
from app.api.categories import router as categories_router
from app.api.drafts import router as drafts_router
from app.api.language import router as language_router
from app.api.market import router as market_router
from app.api.original_watch import router as original_watch_router
from app.api.originals import router as originals_router
from app.api.overview import router as overview_router
from app.api.products import router as products_router
from app.api.publications import router as publications_router
from app.api.settings import router as settings_router
from app.api.templates import router as templates_router
from app.core.config import settings
from app.core.errors import ServiceError
from app.core.i18n import LANGUAGE_NAMES, SUPPORTED_LANGUAGES, catalog_for_browser, translate
from app.jobs.auto_copy import auto_copy_loop
from app.jobs.monitor import monitor_loop
from app.jobs.original_watch import original_watch_loop
from app.jobs.runner import publication_worker_loop
from app.services.language import LANGUAGE_COOKIE, request_language
from app.telegram import main as telegram_bot

# Uvicorn configures only its own loggers; show the application's INFO
# messages (worker progress, publication results) in the console too.
logging.basicConfig(format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("app").setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = []

    if settings.PUBLICATION_WORKER_ENABLED:
        tasks.append(asyncio.create_task(publication_worker_loop(), name="publication-worker"))
    if settings.MONITOR_ENABLED:
        tasks.append(asyncio.create_task(monitor_loop(), name="monitor"))
    if settings.FUNPAY_GOLDEN_KEY:
        # Idle until auto-copy is switched on in the UI.
        tasks.append(asyncio.create_task(auto_copy_loop(), name="auto-copy"))
        tasks.append(asyncio.create_task(original_watch_loop(), name="original-watch"))
    if telegram_bot.runs_in_server():
        # One command for everything: the bot polls Telegram inside this process.
        tasks.append(asyncio.create_task(telegram_bot.run_in_server(), name="telegram-bot"))

    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass


BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="FunPay AutoBot",
    description="Control panel for marketplace listing automation",
    version="0.1.0",
    lifespan=lifespan,
)

LOCAL_HOST_ORIGINS = {
    "127.0.0.1:8000": "http://127.0.0.1:8000",
    "localhost:8000": "http://localhost:8000",
}
FORWARDED_HEADERS = {
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-port",
    "x-forwarded-prefix",
    "x-forwarded-proto",
}
SAFE_HTTP_METHODS = {"GET", "HEAD", "OPTIONS"}


@app.middleware("http")
async def restrict_to_loopback(request: Request, call_next):
    client = request.client
    try:
        is_loopback = client is not None and ip_address(client.host).is_loopback
    except ValueError:
        is_loopback = False

    if not is_loopback:
        return JSONResponse(
            status_code=403,
            content={"detail": "The web panel is available only on this computer."},
        )

    host_headers = request.headers.getlist("host")
    if len(host_headers) != 1:
        return JSONResponse(status_code=400, content={"detail": "Invalid Host header."})

    host = host_headers[0].casefold()
    expected_origin = LOCAL_HOST_ORIGINS.get(host)
    if expected_origin is None:
        return JSONResponse(status_code=400, content={"detail": "Invalid Host header."})

    if any(header in request.headers for header in FORWARDED_HEADERS):
        return JSONResponse(status_code=403, content={"detail": "Forwarded requests are not allowed."})

    origin_headers = request.headers.getlist("origin")
    if len(origin_headers) > 1:
        return JSONResponse(status_code=403, content={"detail": "Ambiguous Origin header."})

    origin = origin_headers[0] if origin_headers else None
    if origin is not None and origin.casefold() != expected_origin:
        return JSONResponse(status_code=403, content={"detail": "Cross-origin requests are not allowed."})

    fetch_site_headers = request.headers.getlist("sec-fetch-site")
    if len(fetch_site_headers) > 1:
        return JSONResponse(status_code=403, content={"detail": "Ambiguous request metadata."})

    fetch_site = fetch_site_headers[0] if fetch_site_headers else None
    if fetch_site is not None and fetch_site.casefold() not in {"same-origin", "none"}:
        return JSONResponse(status_code=403, content={"detail": "Cross-origin requests are not allowed."})

    if request.method not in SAFE_HTTP_METHODS:
        if origin is None or (fetch_site is not None and fetch_site.casefold() != "same-origin"):
            return JSONResponse(status_code=403, content={"detail": "A same-origin request is required."})

    return await call_next(request)


def language_of(request: Request) -> str:
    """Language of this request: cookie, saved choice, browser preference."""
    return request_language(request.cookies.get(LANGUAGE_COOKIE), request.headers.get("accept-language"))


@app.exception_handler(ServiceError)
async def service_error_handler(request: Request, error: ServiceError):
    return JSONResponse(
        status_code=error.status_code,
        content={"detail": translate(error.message, language_of(request))},
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, error: StarletteHTTPException):
    detail = error.detail
    if isinstance(detail, str):
        detail = translate(detail, language_of(request))
    return JSONResponse(status_code=error.status_code, content={"detail": detail}, headers=error.headers)


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request: Request, error: SQLAlchemyError):
    logging.getLogger("app.db").exception("Database error", exc_info=error)
    return JSONResponse(
        status_code=500,
        content={"detail": translate("Помилка бази даних. Спробуй ще раз.", language_of(request))},
    )


app.include_router(products_router)
app.include_router(categories_router)
app.include_router(settings_router)
app.include_router(language_router)
app.include_router(drafts_router)
app.include_router(publications_router)
app.include_router(templates_router)
app.include_router(market_router)
app.include_router(overview_router)
app.include_router(auto_copy_router)
app.include_router(originals_router)
app.include_router(original_watch_router)

app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static",
)

templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals["app_version"] = app.version


def static_url(name: str) -> str:
    """/static/<name>?v=<file mtime>: a changed file gets a new URL, so the
    browser never keeps showing an old cached stylesheet or script."""
    try:
        version = int((BASE_DIR / "static" / name).stat().st_mtime)
    except OSError:
        version = 0
    return f"/static/{name}?v={version}"


templates.env.globals["static_url"] = static_url


def price_context() -> dict:
    """FunPay account currency and copy price multiplier for page scripts."""
    from app.db.session import SessionLocal
    from app.services.app_settings import funpay_currency, price_multiplier

    try:
        with SessionLocal() as db:
            return {"currency": funpay_currency(db) or "", "multiplier": float(price_multiplier(db))}
    except Exception:  # the page must render even without the database
        return {"currency": "", "multiplier": 1.0}


templates.env.globals["price_context"] = price_context


@pass_context
def _translate_in_template(context, text: str, *args) -> str:
    """{{ _("Ukrainian text", arg0, arg1) }} in a template."""
    return translate(text, context.get("lang"), *args)


templates.env.globals["_"] = _translate_in_template
templates.env.globals["language_names"] = LANGUAGE_NAMES


def render_page(request: Request, name: str, active_page: str, **context):
    language = language_of(request)
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={
            "active_page": active_page,
            "lang": language,
            "i18n_url": i18n_script_url(language),
            **context,
        },
    )


def i18n_script_url(language: str) -> str:
    """The script with the browser translations; the version changes with the catalog files."""
    from app.core.i18n import CATALOG_DIR

    stamp = 0
    for path in (CATALOG_DIR / language).glob("*.json") if language != "uk" else []:
        stamp = max(stamp, int(path.stat().st_mtime))
    return f"/i18n.js?lang={language}&v={stamp}"


@app.get("/i18n.js", include_in_schema=False)
def i18n_script(lang: str = "uk"):
    """Translations for texts that scripts build in the browser."""
    import json

    from fastapi.responses import Response

    language = lang if lang in SUPPORTED_LANGUAGES else "uk"
    payload = {"lang": language, "messages": catalog_for_browser(language)}
    body = "window.I18N = " + json.dumps(payload, ensure_ascii=False) + ";"
    return Response(body, media_type="text/javascript", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def dashboard(request: Request):
    return render_page(request, "index.html", "home")


@app.get("/originals", response_class=HTMLResponse, include_in_schema=False)
def originals_page(request: Request):
    return render_page(request, "originals.html", "originals")


@app.get("/health")
async def health():
    return {"status": "ok", "app": "FunPay AutoBot"}


@app.get("/products", response_class=HTMLResponse, include_in_schema=False)
def products_page(request: Request):
    return render_page(request, "products.html", "products")


@app.get("/drafts", response_class=HTMLResponse, include_in_schema=False)
def drafts_page(request: Request):
    return render_page(request, "drafts.html", "drafts")


@app.get("/publications", response_class=HTMLResponse, include_in_schema=False)
def publications_page(request: Request):
    return render_page(
        request,
        "publications.html",
        "publications",
        worker_enabled=settings.PUBLICATION_WORKER_ENABLED,
    )


@app.get("/market", response_class=HTMLResponse, include_in_schema=False)
def market_page(request: Request):
    return render_page(request, "market.html", "market")


@app.get("/auto-copy", response_class=HTMLResponse, include_in_schema=False)
def auto_copy_page(request: Request):
    return render_page(request, "auto_copy.html", "auto-copy")


@app.get("/templates", response_class=HTMLResponse, include_in_schema=False)
def templates_page(request: Request):
    # Templates belong to the drafts section of the menu.
    return render_page(request, "templates.html", "drafts")


@app.get("/settings", response_class=HTMLResponse, include_in_schema=False)
def settings_page(request: Request):
    return render_page(request, "settings.html", "settings")
