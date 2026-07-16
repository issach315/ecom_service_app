"""
Global exception handlers — the single place where any exception raised
anywhere in the application gets translated into the standard error JSON
shape (error_response.py).

Why this file exists
---------------------
Without global handlers, every route function would need its own
try/except around every call into the service layer, repeating the same
"build an error response" logic dozens of times (violates DRY) and risking
inconsistency (one route forgets to catch something, and a raw traceback
leaks to the client). FastAPI (via Starlette) lets us register a handler
PER EXCEPTION TYPE, once, at app startup — see `register_exception_handlers`
below, called once from `main.py`. From then on, simply *raising* the right
exception type anywhere in the codebase — a repository, a service, a route —
is enough; this file guarantees it becomes the right HTTP response.

How FastAPI picks which handler runs
--------------------------------------
When a route (or anything it calls) raises an exception, Starlette looks at
the exception's class and its base classes (its MRO — Method Resolution
Order) and calls the handler registered for the *most specific* matching
type. That's why we can register a handler for `AppException` (the base
class in custom_exceptions.py) and have it automatically catch
`ProductNotFoundException`, `DuplicateSKUException`, etc. — every one of
them IS-A `AppException`. Similarly, `IntegrityError` IS-A `SQLAlchemyError`,
so registering both, with `IntegrityError` more specific, means integrity
violations get their own 409 handling while every other DB error falls
through to the generic 500 handler.
"""

import json
import logging

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.error_broadcaster import broadcaster
from app.exceptions.custom_exceptions import AppException
from app.exceptions.error_response import ErrorResponse
from app.repositories.error_log_repository import save_error_log

# Module-level logger. Using `__name__` means log records are tagged with
# "app.exceptions.handlers", so log output/filters can tell exactly which
# module emitted a given line — far more useful than one undifferentiated
# root logger for the whole app.
logger = logging.getLogger(__name__)


async def _record_error(*, request: Request, message: str, error_code: str, status_code: int) -> None:
    """
    Persist a real (bug/dependency-failure-class) error to `error_logs` and
    push it to any dashboard tabs connected to the SSE stream (api/dashboard.py).

    Only called from the three handlers below that already call
    `logger.exception` — i.e. genuine 5xx/502 failures, never the expected
    4xx business/validation exceptions handled elsewhere in this file, so
    the dashboard stays a signal of "something is actually broken", not
    every routine 404/409 a client happens to trigger.

    Best-effort: this must never turn an already-failing request into a
    worse one (e.g. a second, unhandled exception from within an exception
    handler), so every failure here is caught and logged, never raised.
    """
    try:
        error_log = await save_error_log(
            method=request.method,
            path=request.url.path,
            status_code=status_code,
            error_code=error_code,
            message=message,
            request_id=getattr(request.state, "request_id", None),
        )
        await broadcaster.publish(
            json.dumps(
                {
                    "id": error_log.id,
                    "method": error_log.method,
                    "path": error_log.path,
                    "status_code": error_log.status_code,
                    "error_code": error_log.error_code,
                    "message": error_log.message,
                    "created_at": error_log.created_at.isoformat(),
                }
            )
        )
    except Exception:
        logger.exception("Failed to persist/broadcast error log entry")


def _build_error_response(
    *,
    request: Request,
    message: str,
    error_code: str,
    status_code: int,
    details: list[dict] | None = None,
) -> JSONResponse:
    """
    Shared helper that every handler below calls to build the final
    response. Centralizing this means the JSON shape is defined in exactly
    one place — if the envelope ever needs a new field, it's added here
    once, not in five separate handler functions.
    """
    body = ErrorResponse(
        message=message,
        error_code=error_code,
        path=request.url.path,
        details=details,
    )
    # `mode="json"` ensures non-JSON-native types (like the `datetime` in
    # ErrorResponse.timestamp) are serialized to strings before JSONResponse
    # hands them to Python's json module, which doesn't know how to
    # serialize a datetime on its own.
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
    """
    Handles every custom business exception (ProductNotFoundException,
    DuplicateSKUException, BusinessValidationException, and any future
    subclass of AppException) — see custom_exceptions.py.

    These are "expected" errors — normal, anticipated outcomes of business
    logic, not bugs — so we log at INFO level, not ERROR. Reserve ERROR-level
    logs for things that indicate the *application* is broken, not things
    that indicate the *request* was invalid or referred to something that
    doesn't exist.
    """
    logger.info(
        "Business exception: %s (error_code=%s, path=%s)",
        exc.message,
        exc.error_code,
        request.url.path,
    )
    return _build_error_response(
        request=request,
        message=exc.message,
        error_code=exc.error_code,
        status_code=exc.status_code,
    )


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """
    Handles Pydantic/FastAPI request validation failures — malformed JSON
    bodies, missing required fields, values out of the range a Field()
    constraint allows, etc. FastAPI raises `RequestValidationError`
    automatically before your route function ever runs; this handler just
    reshapes FastAPI's default error body into our standard envelope
    instead of FastAPI's own {"detail": [...]} default shape.

    `exc.errors()` returns a list of dicts like:
        {"type": "greater_than", "loc": ("body", "price"), "msg": "Input should be greater than 0", ...}
    We pass that through as `details` so a frontend can highlight the exact
    field(s) that failed, while `message` stays a short human summary.
    """
    logger.info("Validation error on %s: %s", request.url.path, exc.errors())
    return _build_error_response(
        request=request,
        message="Request validation failed",
        error_code="VALIDATION_ERROR",
        # RFC 9110 renamed the 422 status phrase from "Unprocessable Entity"
        # to "Unprocessable Content"; Starlette deprecated the old constant
        # name accordingly, so we use the current one.
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        details=exc.errors(),
    )


async def integrity_error_handler(request: Request, exc: IntegrityError) -> JSONResponse:
    """
    Handles database-level constraint violations — most commonly, a UNIQUE
    constraint violation (e.g. the `sku` unique index) that slipped past our
    application-level uniqueness check due to a race condition (two
    concurrent requests both passed the "is this SKU free?" check before
    either had committed its insert).

    Note this is registered SEPARATELY from the broader `SQLAlchemyError`
    handler below, and takes precedence for this specific error type — see
    the module docstring's explanation of MRO-based handler resolution.
    We return 409 Conflict here (same status/spirit as
    DuplicateSKUException) rather than a generic 500, because this is still
    fundamentally a "conflicts with existing data" situation, not a broken
    server.
    """
    logger.warning("Database integrity error on %s: %s", request.url.path, str(exc.orig))
    return _build_error_response(
        request=request,
        message="The request conflicts with existing data (e.g. a duplicate unique value)",
        error_code="DATA_INTEGRITY_CONFLICT",
        status_code=status.HTTP_409_CONFLICT,
    )


async def storage_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    Handles failures talking to the S3-compatible bucket (Railway Bucket):
    `ClientError` (the bucket rejected the request — bad credentials, bucket
    doesn't exist, etc.) and `BotoCoreError` (connection-level failures —
    unreachable endpoint, timeout). Registered for both, same as
    `integrity_error_handler` is split out from the general SQLAlchemy
    handler below: a bucket outage is a distinct, expected-in-production
    failure mode, not a bug in this application.

    502 Bad Gateway: this app is acting as a client to an upstream service
    (the bucket) that failed — the correct status for "a dependency this
    server relies on didn't respond correctly", as opposed to 500 (this
    server itself is broken).
    """
    logger.exception("Object storage error on %s", request.url.path)
    message = "The image storage service is temporarily unavailable. Please try again later."
    await _record_error(
        request=request,
        message=message,
        error_code="IMAGE_STORAGE_ERROR",
        status_code=status.HTTP_502_BAD_GATEWAY,
    )
    return _build_error_response(
        request=request,
        message=message,
        error_code="IMAGE_STORAGE_ERROR",
        status_code=status.HTTP_502_BAD_GATEWAY,
    )


async def database_exception_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    """
    Catch-all for any other database error: connection dropped mid-query,
    a deadlock, a syntax error in a hand-written query, MySQL itself being
    unreachable, etc.

    Deliberately does NOT include `str(exc)` in the client-facing message —
    raw database error text can reveal table/column names, driver
    internals, or query structure, which is unnecessary information
    disclosure to an API client (a mild but real security concern). The
    full exception IS logged server-side via `logger.exception(...)` (which
    captures the full stack trace), so it's fully available for debugging —
    just not shipped over the wire.
    """
    logger.exception("Unhandled database error on %s", request.url.path)
    # Log the real exception text here (not the generic client-facing
    # message) — same "never ship internals to the client, but keep them
    # server-side for debugging" rule the module docstring above describes,
    # now extended to the dashboard as well as the process logs.
    await _record_error(
        request=request,
        message=f"SQLAlchemyError: {exc}",
        error_code="DATABASE_ERROR",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
    return _build_error_response(
        request=request,
        message="A database error occurred while processing your request",
        error_code="DATABASE_ERROR",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    The final safety net: catches literally anything not already handled by
    a more specific handler above (a bug, an unexpected third-party library
    exception, etc.). Without this, an uncaught exception would bubble all
    the way up to Starlette's own default handler, which — depending on
    `debug` mode — can return an HTML stack trace page instead of the JSON
    API error shape every other endpoint returns.

    Same reasoning as database_exception_handler: log everything server-side,
    reveal nothing internal to the client.
    """
    logger.exception("Unhandled exception on %s", request.url.path)
    await _record_error(
        request=request,
        message=f"{type(exc).__name__}: {exc}",
        error_code="INTERNAL_SERVER_ERROR",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
    return _build_error_response(
        request=request,
        message="An unexpected error occurred. Please try again later.",
        error_code="INTERNAL_SERVER_ERROR",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """
    Wire every handler above onto the FastAPI app instance. Called exactly
    once, from `main.py`, during app creation.

    Order does not matter for correctness here (Starlette resolves by MRO
    specificity, not registration order), but they're listed from most to
    least specific for readability.
    """
    app.add_exception_handler(AppException, app_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(IntegrityError, integrity_error_handler)
    app.add_exception_handler(ClientError, storage_exception_handler)
    app.add_exception_handler(BotoCoreError, storage_exception_handler)
    app.add_exception_handler(SQLAlchemyError, database_exception_handler)
    app.add_exception_handler(Exception, global_exception_handler)
