"""
Persistence for `ErrorLog` rows — the `error_logs` table backing the live
error dashboard (see api/dashboard.py).

Why this uses its own `AsyncSessionLocal()` instead of the request's session
--------------------------------------------------------------------------
This is called from inside the global exception handlers (exceptions/
handlers.py), at the point a request has already failed. Two of those
handlers (`database_exception_handler`, `integrity_error_handler`'s sibling)
fire precisely because the request's own DB session hit an error — reusing
that same session to record the failure would mean writing through a
connection that may already be in a failed transaction state. A fresh,
independent session (same pattern `core/database.get_db` builds one per
request) avoids that entirely, at the cost of one extra pooled connection
checkout — an acceptable trade for a code path that only runs when
something has already gone wrong.
"""

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.error_log import ErrorLog


async def save_error_log(
    *,
    method: str,
    path: str,
    status_code: int,
    error_code: str,
    message: str,
    request_id: str | None,
) -> ErrorLog:
    """Insert one error log row and return it (with `id`/`created_at` populated)."""
    async with AsyncSessionLocal() as session:
        error_log = ErrorLog(
            method=method,
            path=path,
            status_code=status_code,
            error_code=error_code,
            message=message,
            request_id=request_id,
        )
        session.add(error_log)
        await session.commit()
        await session.refresh(error_log)
        return error_log


async def get_recent_error_logs(limit: int = 50) -> list[ErrorLog]:
    """Fetch the most recent error logs, newest first — used to seed the dashboard's initial page load."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(ErrorLog).order_by(ErrorLog.created_at.desc()).limit(limit))
        return list(result.scalars().all())
