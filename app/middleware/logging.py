"""
Request logging middleware: logs method, URL, status code, execution time,
and a unique request ID for every single request the API handles.

Why this file exists
---------------------
Once this app is deployed, nobody's watching it run in a terminal — the
ONLY record of "what happened" for a given request is whatever got logged.
Middleware is the right tool for this because it wraps EVERY request
automatically; unlike putting a `logger.info(...)` call inside each route
function, there's no way for a future endpoint to "forget" to log itself,
because the logging happens outside and around the route entirely.

How FastAPI/Starlette middleware works
-----------------------------------------
Middleware sits between the raw incoming request and the route handler.
`BaseHTTPMiddleware.dispatch(request, call_next)` receives the request,
and `call_next(request)` is what actually runs the rest of the middleware
chain and finally the matched route handler, returning its `Response`. Any
code BEFORE `await call_next(request)` runs before the route; any code
AFTER runs after the route returns but before the client receives the
response — which is exactly where we can measure elapsed time and inspect
the final status code.

Why `BaseHTTPMiddleware` and not a raw ASGI middleware
----------------------------------------------------------
Starlette also supports writing middleware as a raw ASGI callable (a
function operating directly on `scope`/`receive`/`send`) — it's more
performant and avoids a few edge cases `BaseHTTPMiddleware` has with
streaming responses/background tasks. For a middleware that only needs to
time a request and read its status code (never touching the request or
response body), those edge cases don't apply, and `BaseHTTPMiddleware`'s
much more readable request/response-oriented API is the better teaching
and maintenance trade-off. If this middleware later needed to, say, log
request/response BODIES, raw ASGI would become the safer choice.
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger("app.request")


def configure_logging(*, debug: bool) -> None:
    """
    Set up Python's root logging configuration once, at application
    startup (called from main.py).

    Why centralize this instead of letting each module call
    `logging.basicConfig()` independently: `basicConfig()` only has an
    effect the FIRST time it's called in a process — calling it from
    multiple places is confusing and fragile (whichever module imports
    first "wins", silently). One explicit call, in one place, at startup,
    removes that ambiguity entirely.

    `level=logging.DEBUG if debug else logging.INFO`: in local development
    (DEBUG=true in .env) we want to see everything, including SQLAlchemy's
    own DEBUG-level internals if enabled; in production, DEBUG-level
    logging is usually too noisy and slightly hurts performance, so INFO
    (which still includes every request log line from this middleware) is
    the sensible default.
    """
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """
    Logs one line per request: method, path, status code, duration, and a
    unique request ID.

    Example log line:
        2026-07-15 15:30:00,123 | INFO     | app.request | GET /api/v1/products -> 200 (12.43ms) [request_id=3f2a9c9e-...]
    """

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # A fresh UUID per request. Stored on `request.state` (Starlette's
        # per-request scratch space) so it's available to anything else
        # handling this same request — e.g. a route or exception handler
        # could read `request.state.request_id` later to include it in its
        # own logs, tying every log line for one request together.
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id

        # `time.perf_counter()`, not `time.time()`: perf_counter is a
        # monotonic clock meant specifically for measuring elapsed
        # durations — it can't jump backwards or forwards due to system
        # clock adjustments (NTP sync, manual clock changes, daylight
        # saving), which `time.time()` (wall-clock time) can. For "how long
        # did this take", perf_counter is the correct tool.
        start_time = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            # If the route (or anything it calls) raised an exception that
            # wasn't already turned into a Response by our exception
            # handlers (Step 7) — which shouldn't normally happen, since
            # those handlers cover AppException/validation/DB/Exception —
            # we still want a log line recording that this request failed
            # and how long it took before re-raising, so nothing is
            # silently swallowed. `logger.exception` includes the full
            # stack trace automatically.
            duration_ms = (time.perf_counter() - start_time) * 1000
            logger.exception(
                "%s %s failed after %.2fms [request_id=%s]",
                request.method,
                request.url.path,
                duration_ms,
                request_id,
            )
            raise

        duration_ms = (time.perf_counter() - start_time) * 1000
        logger.info(
            "%s %s -> %s (%.2fms) [request_id=%s]",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            request_id,
        )

        # Echo the request ID back as a response header. This is a common
        # production practice: if a user reports "I got an error at
        # 3:15pm", support/engineering can ask for this header's value from
        # their browser network tab and grep it directly out of the logs —
        # turning a vague bug report into an exact log line in seconds.
        response.headers["X-Request-ID"] = request_id
        return response
