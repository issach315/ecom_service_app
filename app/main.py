"""
Application entrypoint: builds and configures the FastAPI app instance.

Why this file exists
---------------------
Every piece built in Steps 1-12 is a self-contained unit — a schema, a
repository, a router — that does nothing by itself. This file is where they
all get ASSEMBLED into one running application: middleware is registered,
exception handlers are wired up, routers are mounted, and the app object
that Uvicorn actually serves is created. Keeping this file thin (it
contains almost no logic of its own, just wiring) is intentional — if
`main.py` grew business logic, there'd be no single place left that shows,
at a glance, the complete shape of the application.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.dashboard import router as dashboard_router
from app.api.v1.products import router as products_router
from app.core.cache import close_redis
from app.core.config import get_settings
from app.core.database import engine
from app.exceptions.handlers import register_exception_handlers
from app.middleware.logging import RequestLoggingMiddleware, configure_logging

settings = get_settings()
configure_logging(debug=settings.debug)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """
    Startup/shutdown hook, using FastAPI's modern `lifespan` context manager
    (the replacement for the older, now-deprecated `@app.on_event("startup")`
    / `@app.on_event("shutdown")` decorators).

    Code before `yield` runs once, when the application starts (before it
    accepts any requests). Code after `yield` runs once, during a graceful
    shutdown. We use this to explicitly dispose of the SQLAlchemy engine's
    connection pool on shutdown — `engine.dispose()` closes every pooled
    connection cleanly, so the process doesn't leave MySQL connections
    dangling when the server stops (the harmless-but-noisy warning we saw
    in Step 8's throwaway scripts, when we didn't call this, is exactly
    what proper shutdown handling here avoids in the real running app).
    """
    logger.info(
        "Starting %s v%s (debug=%s, cache_enabled=%s)",
        settings.app_name,
        settings.app_version,
        settings.debug,
        settings.cache_enabled,
    )
    yield
    logger.info("Shutting down %s - disposing database connection pool", settings.app_name)
    await engine.dispose()
    await close_redis()


def create_app() -> FastAPI:
    """
    Build the FastAPI application.

    Wrapped in a factory function (rather than just instantiating `FastAPI()`
    directly at module level) so tests (Step 15) can call this again to get
    a fresh, independently-configured app instance if ever needed — a small
    but genuine testability benefit over a bare module-level singleton.
    """
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "A production-style Product Management REST API, built as a "
            "layered-architecture FastAPI learning project: Presentation "
            "(api/) -> Business (services/) -> Persistence (repositories/) -> MySQL."
        ),
        lifespan=lifespan,
    )

    # --- Middleware ----------------------------------------------------------
    # Order matters: the LAST middleware added ends up OUTERMOST, running
    # first on the way in and last on the way out (verified in this
    # project's own testing — see Step 13's notes). We want CORSMiddleware
    # outermost so it can attach CORS headers to every single response,
    # including ones that never reach our own logging logic (e.g. a
    # browser's CORS preflight OPTIONS request, which Starlette's
    # CORSMiddleware short-circuits and answers directly).
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # --- Exception handlers ---------------------------------------------------
    # One call wires up every handler from Step 7 (AppException subclasses,
    # validation errors, database errors, and the final catch-all).
    register_exception_handlers(app)

    # --- Routers ---------------------------------------------------------------
    # `settings.api_v1_prefix` ("/api/v1") is applied here, not inside
    # products.py's own `APIRouter(prefix="/products", ...)` — this keeps
    # "what URL prefix does the v1 API live under" a deployment/versioning
    # concern owned by main.py, separate from "what path does this specific
    # resource live at" owned by the router itself. Final route:
    # /api/v1/products.
    app.include_router(products_router, prefix=settings.api_v1_prefix)

    # Unversioned, unprefixed: an internal operational page (/dashboard,
    # /dashboard/stream), not part of the api_v1_prefix JSON API contract —
    # see api/dashboard.py's module docstring.
    app.include_router(dashboard_router)

    @app.get("/__temp_test_boom__", include_in_schema=False)
    async def _temp_test_boom() -> None:
        raise RuntimeError("temporary verification error - safe to ignore")

    @app.get("/health", tags=["Health"], summary="Liveness/readiness probe")
    async def health_check() -> dict[str, str]:
        """
        A minimal, dependency-free endpoint that returns 200 as long as the
        process is up and able to handle requests at all.

        Why this exists and why it deliberately does NOT touch the
        database: container orchestrators (Kubernetes, ECS, etc.) and load
        balancers poll a health endpoint frequently to decide whether to
        keep routing traffic to this instance, or restart it. If this
        endpoint queried MySQL, a slow/degraded database would make an
        otherwise-healthy application process look unhealthy too — cascading
        one problem into an unrelated one, and potentially causing an
        orchestrator to kill and restart perfectly good app instances during
        a database blip. A real production system would typically add a
        SEPARATE `/health/db` or `/ready` endpoint for DB-inclusive checks,
        used differently (readiness vs liveness) — out of scope for this
        project, but worth knowing the distinction exists.
        """
        return {"status": "ok"}

    return app


app = create_app()
