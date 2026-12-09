"""FastAPI application factory, lifespan wiring, exception handlers, and SPA mount."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, status
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from app import __version__
from app.api import api_router
from app.collectors import BaseCollector, build_collectors
from app.core.config import Settings, get_settings, load_company_profile
from app.core.exceptions import (
    DatabaseUnavailableError,
    LeadNotFoundError,
    NotificationChannelUnavailableError,
    PipelineAlreadyRunningError,
    StorageError,
)
from app.core.logging import get_logger, setup_logging
from app.core.rate_limit import AirtableRateLimiter
from app.db.models import RunTrigger
from app.db.session import create_engine, create_session_factory
from app.filters import PreFilter
from app.llm import BaseLLMQualifier, build_llm_qualifier
from app.notifiers import BaseNotifier, build_active_notifiers
from app.services import LeadService, PipelineService, SchedulerManager

logger = get_logger(__name__)

_STATIC_DIR = Path(__file__).resolve().parent / "static"


def _register_exception_handlers(fastapi_app: FastAPI) -> None:
    """Map custom domain exceptions to clean HTTP JSON error responses."""

    @fastapi_app.exception_handler(LeadNotFoundError)
    async def _lead_not_found_handler(_request: Request, exc: LeadNotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @fastapi_app.exception_handler(PipelineAlreadyRunningError)
    async def _pipeline_conflict_handler(
        _request: Request,
        exc: PipelineAlreadyRunningError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc)},
        )

    @fastapi_app.exception_handler(DatabaseUnavailableError)
    async def _db_unavailable_handler(
        _request: Request,
        exc: DatabaseUnavailableError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": str(exc)},
        )

    @fastapi_app.exception_handler(StorageError)
    async def _storage_error_handler(_request: Request, exc: StorageError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": str(exc)},
        )

    @fastapi_app.exception_handler(NotificationChannelUnavailableError)
    async def _notification_unavailable_handler(
        _request: Request,
        exc: NotificationChannelUnavailableError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": str(exc)},
        )


def create_app(
    settings: Settings | None = None,
    *,
    enable_scheduler: bool = True,
    http_client: httpx.AsyncClient | None = None,
    collectors: Sequence[BaseCollector] | None = None,
    llm_qualifier: BaseLLMQualifier | None = None,
    notifiers: Sequence[BaseNotifier] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application with async lifespan management."""

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        runtime_settings = settings or get_settings()
        setup_logging(runtime_settings.log_level)

        profile = load_company_profile(runtime_settings.company_profile_path)
        engine = create_engine(runtime_settings.database_url)
        session_factory = create_session_factory(engine)

        owns_http_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=runtime_settings.http_timeout_seconds)

        active_collectors = (
            list(collectors) if collectors is not None else build_collectors(runtime_settings)
        )
        pre_filter = PreFilter.from_settings(runtime_settings)
        qualifier = llm_qualifier or build_llm_qualifier(runtime_settings, profile=profile)
        airtable_limiter = AirtableRateLimiter(
            base_rps=runtime_settings.airtable_base_rps,
            pat_rps=runtime_settings.airtable_pat_rps,
        )
        active_notifiers = (
            list(notifiers)
            if notifiers is not None
            else build_active_notifiers(runtime_settings, airtable_rate_limiter=airtable_limiter)
        )

        pipeline = PipelineService(
            settings=runtime_settings,
            session_factory=session_factory,
            http_client=client,
            collectors=active_collectors,
            pre_filter=pre_filter,
            llm_qualifier=qualifier,
            notifiers=active_notifiers,
        )
        lead_service = LeadService(session_factory=session_factory)

        try:
            await pipeline.mark_stale_running_runs_failed()
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("Could not reconcile stale running scrape runs on startup: %s", exc)

        scheduler: SchedulerManager | None = None
        if enable_scheduler:
            scheduler = SchedulerManager(
                pipeline=pipeline,
                interval_minutes=runtime_settings.scrape_interval_minutes,
            )
            scheduler.start()

        fastapi_app.state.settings = runtime_settings
        fastapi_app.state.engine = engine
        fastapi_app.state.session_factory = session_factory
        fastapi_app.state.pipeline = pipeline
        fastapi_app.state.lead_service = lead_service
        fastapi_app.state.collectors = active_collectors
        fastapi_app.state.notifiers = active_notifiers
        fastapi_app.state.scheduler = scheduler

        startup_task: asyncio.Task[object] | None = None
        if runtime_settings.run_scrape_on_startup:

            async def _startup_scrape() -> None:
                try:
                    await pipeline.run(trigger=RunTrigger.SCHEDULED)
                except Exception as exc:
                    logger.warning("Startup scrape run failed: %s", exc)

            startup_task = asyncio.create_task(_startup_scrape())
            fastapi_app.state.startup_task = startup_task

        logger.info(
            "Started %s v%s (llm=%s, collectors=%s, notifiers=%s)",
            runtime_settings.app_name,
            __version__,
            runtime_settings.llm_provider,
            [c.source_name for c in active_collectors],
            [n.channel_name for n in active_notifiers],
        )

        try:
            yield
        finally:
            if startup_task is not None and not startup_task.done():
                startup_task.cancel()
                with suppress(asyncio.CancelledError):
                    await startup_task
            if scheduler is not None:
                scheduler.shutdown()
            await qualifier.close()
            if owns_http_client:
                await client.aclose()
            await engine.dispose()
            logger.info("Stopped %s cleanly.", runtime_settings.app_name)

    app_title = settings.app_name if settings is not None else "Robomate LeadGen"
    fastapi_app = FastAPI(
        title=app_title,
        version=__version__,
        lifespan=lifespan,
    )
    _register_exception_handlers(fastapi_app)

    @fastapi_app.middleware("http")
    async def _security_headers_middleware(request: Request, call_next: object) -> Response:
        response: Response = await call_next(request)  # type: ignore[operator]
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )
        return response

    fastapi_app.include_router(api_router)

    if _STATIC_DIR.is_dir():
        fastapi_app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @fastapi_app.get("/", include_in_schema=False)
    async def root() -> Response:
        index_file = _STATIC_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return JSONResponse(
            {
                "service": app_title,
                "version": __version__,
                "docs": "/docs",
                "health": "/api/health",
            }
        )

    return fastapi_app


app = create_app()
