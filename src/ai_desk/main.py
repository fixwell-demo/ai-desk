import secrets
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from anthropic import AsyncAnthropic
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Route

from ai_desk.approvals.page import PAGE_SIZE, card
from ai_desk.approvals.routes import router as approvals_router
from ai_desk.approvals.service import list_items
from ai_desk.claude import create_client
from ai_desk.config import Settings, get_settings
from ai_desk.db import check_database, create_engine, create_sessionmaker
from ai_desk.documents.routes import router as documents_router
from ai_desk.documents.samples import load_document_samples
from ai_desk.evals.page import page_context
from ai_desk.evals.publish import PublishedReport, load_reports
from ai_desk.mcp_server import demo as mcp_demo
from ai_desk.mcp_server.server import McpEndpoint, build_service
from ai_desk.runs.cors import RunsCorsMiddleware
from ai_desk.runs.mcp_log import McpLog, recorder
from ai_desk.runs.routes import router as runs_router
from ai_desk.runs.sources import load_injection_run
from ai_desk.security import (
    MCP_PATH,
    MCP_REQUESTS_PER_MINUTE,
    RequestGuardMiddleware,
    SecurityHeadersMiddleware,
)
from ai_desk.triage.directory import FixtureDirectory
from ai_desk.triage.limits import LiveSlots, SlidingWindowLimiter
from ai_desk.triage.routes import router as triage_router
from ai_desk.triage.samples import load_samples
from ai_desk.triage.service import MAX_CONCURRENT_LIVE, log_database_error

PACKAGE_DIR = Path(__file__).parent


def _encodable(value: object) -> object:
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    return value


async def _invalid_request(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)  # noqa: S101 - registered for it alone
    # FastAPI's default repeats the input, and text that is not valid Unicode cannot be encoded:
    # the answer would be a 500.
    detail = [
        {
            "type": item["type"],
            "loc": [_encodable(part) for part in item["loc"]],
            "msg": _encodable(item["msg"]),
        }
        for item in error.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)


def create_app(
    settings: Settings | None = None,
    *,
    claude_client: AsyncAnthropic | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """A client passed in stays the caller's to close."""
    settings = settings or get_settings()
    limiter = SlidingWindowLimiter(settings.requests_per_minute)
    production = settings.environment == "production"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.settings = settings
        app.state.clock = clock
        configured = {
            "automation": settings.hmac_secret_automation,
            "ops-app": settings.hmac_secret_ops_app,
        }
        app.state.hmac_secrets = {
            name: secret.get_secret_value().encode()
            for name, secret in configured.items()
            if secret is not None
        }
        app.state.directory = FixtureDirectory()
        app.state.samples = load_samples()
        app.state.document_samples = load_document_samples()
        app.state.reports = load_reports(settings.reports_dir)
        app.state.injection_run = load_injection_run()
        app.state.mcp_log = McpLog()
        app.state.limiter = limiter
        app.state.live_slots = LiveSlots(MAX_CONCURRENT_LIVE)
        # Without a configured secret the hashes only need to agree within this process.
        app.state.ip_hash_secret = (
            settings.ip_hash_secret.get_secret_value().encode()
            if settings.ip_hash_secret
            else secrets.token_bytes(32)
        )
        own_client = create_client(settings) if claude_client is None else None
        app.state.claude_client = claude_client or own_client
        engine = create_engine(settings)
        app.state.engine = engine
        app.state.sessionmaker = create_sessionmaker(engine)
        try:
            # Built here and not with the app: its session manager runs once per instance.
            middleware = [recorder(app.state.mcp_log)]
            async with build_service(settings, middleware=middleware) as app.state.mcp:
                yield
        finally:
            if own_client is not None:
                await own_client.close()
            await engine.dispose()

    app = FastAPI(
        title="Fixwell AI desk",
        lifespan=lifespan,
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
    )
    # The last one added is the outermost: the security headers cover the guard's refusals.
    app.add_middleware(
        RequestGuardMiddleware,
        limiter=limiter,
        mcp_limiter=SlidingWindowLimiter(MCP_REQUESTS_PER_MINUTE),
        ip_header=settings.client_ip_header,
    )
    app.add_middleware(RunsCorsMiddleware, origins=settings.hub_origin_list)
    app.add_middleware(SecurityHeadersMiddleware, hsts=production)
    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")
    # Jinja2Templates autoescapes .html templates.
    templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
    app.include_router(triage_router)
    app.include_router(documents_router)
    app.include_router(approvals_router)
    app.include_router(mcp_demo.router)
    app.include_router(runs_router)
    # A route and not a mount: exactly this path, with every method.
    app.router.routes.append(Route(MCP_PATH, McpEndpoint()))
    app.add_exception_handler(RequestValidationError, _invalid_request)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        if await check_database(request.app.state.engine):
            return JSONResponse({"status": "ok", "database": "ok"})
        return JSONResponse({"status": "unavailable", "database": "down"}, status_code=503)

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "index.html")

    @app.get("/triage", response_class=HTMLResponse)
    async def triage_page(request: Request) -> HTMLResponse:
        samples = list(request.app.state.samples.values())
        return templates.TemplateResponse(request, "triage.html", {"samples": samples})

    @app.get("/extract", response_class=HTMLResponse)
    async def extract_page(request: Request) -> HTMLResponse:
        samples = list(request.app.state.document_samples.values())
        return templates.TemplateResponse(request, "extract.html", {"samples": samples})

    @app.get("/approvals", response_class=HTMLResponse)
    async def approvals_page(request: Request) -> HTMLResponse:
        try:
            rows = await list_items(request.app.state.sessionmaker, limit=PAGE_SIZE)
            cards = [card(row) for row in rows]
        except SQLAlchemyError as error:
            log_database_error(error)
            cards = None
        return templates.TemplateResponse(
            request,
            "approvals.html",
            {"cards": cards, "page_size": PAGE_SIZE},
            status_code=503 if cards is None else 200,
        )

    @app.get("/mcp-demo", response_class=HTMLResponse)
    async def mcp_demo_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "mcp_demo.html", mcp_demo.page_context(request))

    def evals_response(request: Request, name: str | None) -> HTMLResponse:
        reports: list[PublishedReport] = request.app.state.reports
        # A name is only ever compared with what was loaded: it never becomes a path.
        shown = next((item for item in reports if name is None or item.name == name), None)
        if name is not None and shown is None:
            raise HTTPException(404)
        return templates.TemplateResponse(request, "evals.html", page_context(reports, shown))

    @app.get("/evals", response_class=HTMLResponse)
    async def latest_evals(request: Request) -> HTMLResponse:
        return evals_response(request, None)

    @app.get("/evals/{name}", response_class=HTMLResponse)
    async def evals_report(request: Request, name: str) -> HTMLResponse:
        return evals_response(request, name)

    return app
