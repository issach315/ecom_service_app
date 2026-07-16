"""
Live error-monitoring dashboard: a server-rendered HTML page (dashboard.html)
plus a Server-Sent Events stream that pushes newly-recorded `error_logs`
rows to it in real time.

Why SSE instead of WebSockets
--------------------------------
This dashboard only ever needs one direction of live data — server to
browser, "here's a new error" — never the reverse. SSE (a plain HTTP
response the browser keeps open and reads incrementally via `EventSource`)
is the simpler tool for a one-way stream: no protocol upgrade, built-in
browser reconnect-on-drop, and it's just an ordinary streaming HTTP
response — no extra library needed beyond what FastAPI/Starlette already
provide.

Why this lives outside `api/v1/`
------------------------------------
Every other router under `api/v1` is a JSON API endpoint, versioned because
it's a contract external clients depend on. This is a server-rendered HTML
page for internal/operational use, not a versioned data contract — it
doesn't belong in the same URL namespace, or the OpenAPI schema, that
`api/v1` routes are documented in.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from fastapi.templating import Jinja2Templates

from app.core.error_broadcaster import broadcaster
from app.repositories.error_log_repository import get_recent_error_logs

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Dashboard"])

# Resolved relative to this file (not the process's current working
# directory), so the templates directory is found regardless of where the
# `uvicorn`/Railway start command is invoked from.
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))

# How often to send an SSE keep-alive comment while no real error occurs.
# Needed because reverse proxies (including Railway's) commonly close an
# idle HTTP connection after ~30-60s with no bytes sent; a `: keep-alive\n\n`
# comment line is invisible to `EventSource.onmessage` but resets that idle
# timer.
_KEEPALIVE_SECONDS = 15


@router.get("/dashboard", summary="Live error log dashboard")
async def error_dashboard(request: Request):
    """Server-rendered page listing the most recent errors, then upgraded live via SSE (see /dashboard/stream)."""
    recent_errors = await get_recent_error_logs(limit=100)
    return templates.TemplateResponse(request, "dashboard.html", {"error_logs": recent_errors})


@router.get("/dashboard/stream", summary="SSE stream of newly-recorded error logs")
async def error_dashboard_stream(request: Request) -> StreamingResponse:
    """
    An endless `text/event-stream` response. The dashboard page's
    `EventSource` connects here; every time any request's exception handler
    calls `_record_error` (exceptions/handlers.py), the resulting JSON is
    pushed to every open connection like this one.
    """

    async def event_generator() -> AsyncIterator[str]:
        async with broadcaster.subscribe() as queue:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event_json = await asyncio.wait_for(queue.get(), timeout=_KEEPALIVE_SECONDS)
                    yield f"data: {event_json}\n\n"
                except TimeoutError:
                    yield ": keep-alive\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Disable proxy-side buffering (nginx and similar) so events
            # reach the browser as they're published, not batched/delayed.
            "X-Accel-Buffering": "no",
        },
    )
