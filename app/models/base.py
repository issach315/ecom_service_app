"""
Shared SQLAlchemy declarative base and mixin columns for all ORM models.

Why this file exists
---------------------
Every model in the app needs to inherit from the same `DeclarativeBase`
subclass — SQLAlchemy uses this shared base to collect metadata about every
mapped table (so Alembic can autogenerate migrations by diffing "what the
models say the schema should be" against "what's actually in the database").
If different models inherited from different bases, Alembic and relationship
loading would silently miss tables.

We also define a `TimestampMixin` here: `created_at`/`updated_at` are needed
on essentially every business table (Product now, likely Order/Category
later). Defining them once and mixing them in avoids retyping the same two
columns — with the same subtle server-side-default behavior — on every model.
"""

from datetime import datetime

from sqlalchemy import func
from sqlalchemy.dialects.mysql import DATETIME as MySQLDateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """
    The declarative base class every ORM model inherits from.

    `DeclarativeBase` (SQLAlchemy 2.0's typed style) replaces the older
    `declarative_base()` factory function from SQLAlchemy 1.x. The 2.0 style
    lets us use `Mapped[...]` type annotations (below) so column types are
    checked by mypy/IDEs, and so `Mapped[int]` vs `Mapped[int | None]`
    communicates nullability directly in the type system instead of only in
    a separate `nullable=True` kwarg.
    """

    pass


class TimestampMixin:
    """
    Adds `created_at` and `updated_at` columns to any model that inherits it.

    Why server-side defaults (`server_default=func.now()`) instead of Python
    defaults (`default=datetime.utcnow`):
    A Python-side default is computed by the application process, using
    *its* clock, at the moment the INSERT statement is being built. A
    server-side default is computed by MySQL itself when the row is written.
    Server-side is more correct here because:
      - It's immune to clock drift between multiple app server instances.
      - It's correct even if a row is inserted by something other than this
        application (a raw SQL script, another service, a DBA fixing data).
      - `onupdate=func.now()` on `updated_at` means MySQL automatically bumps
        this column on every UPDATE — we never have to remember to set it
        manually in application code, which is a common source of stale
        `updated_at` values in hand-rolled update logic.
    """

    # `MySQLDateTime(fsp=6)`, not plain `DateTime`: MySQL's default DATETIME
    # column stores only whole seconds. Two writes that happen within the
    # same second (very possible under real request load, and even in our
    # own manual testing above) become indistinguishable by timestamp,
    # which silently breaks anything that orders or compares by time —
    # audit trails, "did this row change" checks, tie-breaking sort
    # stability. `fsp=6` (fractional seconds precision) stores microsecond
    # resolution instead, matching what `func.now()` and Python's own
    # `datetime` can represent. This is a MySQL-dialect-specific type
    # (`sqlalchemy.dialects.mysql.DATETIME`, not the generic
    # `sqlalchemy.DateTime`) — an acceptable, deliberate trade-off here
    # since this project targets MySQL exclusively per its requirements.
    created_at: Mapped[datetime] = mapped_column(
        MySQLDateTime(fsp=6),
        server_default=func.now(fsp=6),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        MySQLDateTime(fsp=6),
        server_default=func.now(fsp=6),
        onupdate=func.now(fsp=6),
        nullable=False,
    )
