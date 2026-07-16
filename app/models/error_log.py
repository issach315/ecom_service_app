"""
The `ErrorLog` ORM model — maps to the `error_logs` MySQL table.

Why this file exists
---------------------
Backs the live error-monitoring dashboard (see api/dashboard.py). Every
5xx-class exception handled by exceptions/handlers.py (a real bug or a
downstream dependency failure — never an expected 4xx business exception)
is persisted here, in addition to Railway's own process logs, so this app
has its own structured, queryable record of failures instead of only raw
log lines that scroll away.
"""

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ErrorLog(Base, TimestampMixin):
    """One row per unhandled/5xx-class error the API returned. `created_at` (from `TimestampMixin`) is the error's timestamp."""

    __tablename__ = "error_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str] = mapped_column(String(100), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)

    # The same UUID `RequestLoggingMiddleware` (middleware/logging.py) stamps
    # on the request and echoes back as the `X-Request-ID` response header —
    # stored here too so a user-reported error can be traced straight back
    # to its exact process log lines.
    request_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    def __repr__(self) -> str:
        return f"<ErrorLog id={self.id} status_code={self.status_code} path={self.path!r}>"
