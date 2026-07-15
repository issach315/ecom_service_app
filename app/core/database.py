"""
Async SQLAlchemy engine, session factory, and the `get_db` FastAPI dependency.

Why this file exists
---------------------
This is where the application actually connects to MySQL. Three distinct
objects are involved, and understanding the difference matters:

  Engine            -> manages a POOL of real TCP connections. Created ONCE.
  async_sessionmaker -> a factory that produces Session objects. Created ONCE.
  AsyncSession       -> one unit-of-work (a handful of queries, then closed).
                        Created FRESH for every request.

Getting this wrong (e.g. sharing one global Session across all requests) is
one of the most common SQLAlchemy mistakes — it causes subtle data leaking
between unrelated requests and eventually crashes under concurrency, because
a single Session/connection is not safe to use from multiple concurrent
asyncio tasks at once.
"""

import logging
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

settings = get_settings()

# --- Engine ----------------------------------------------------------------
# `create_async_engine` does NOT open a connection immediately — it lazily
# opens connections as they're needed and keeps up to `pool_size` of them
# alive in a pool for reuse. This call is cheap and safe to run at import time.
#
# Parameters explained:
#   pool_size       -> number of persistent connections kept open and ready.
#   max_overflow    -> extra *temporary* connections allowed beyond pool_size
#                      during traffic spikes; closed again once no longer needed.
#   pool_recycle    -> forcibly recycle (close + reopen) a connection after N
#                      seconds. MySQL servers close idle connections after
#                      their own timeout (`wait_timeout`, often 8 hours, but
#                      can be much lower on managed/shared hosts); without
#                      pool_recycle, SQLAlchemy might hand out a connection
#                      the *server* already silently closed, causing a
#                      "MySQL server has gone away" error mid-request.
#   pool_pre_ping   -> before handing out a pooled connection, SQLAlchemy
#                      sends a cheap "is this connection still alive?" check
#                      first. Adds a tiny bit of latency but eliminates an
#                      entire class of "connection was already closed" errors
#                      in production — cheap insurance, always worth enabling.
#   echo            -> deliberately left False here — see the note below.
#
# Why NOT `echo=settings.db_echo_sql`, even though that seems like the
# obvious way to wire up the DB_ECHO_SQL setting: SQLAlchemy's `echo=True`
# attaches its OWN logging.StreamHandler directly to the "sqlalchemy.engine"
# logger the first time an engine is created. Since that logger also
# propagates up to the root logger (Python's default), and this app's
# `configure_logging()` (middleware/logging.py) separately attaches a
# formatted handler to the root logger, every SQL statement would be
# printed TWICE — once raw/unformatted via SQLAlchemy's own handler, once
# formatted via ours. The documented, correct fix (see SQLAlchemy's own
# logging docs) is to never use `echo=True` in an app with its own logging
# configuration, and instead control SQL statement visibility purely via
# the logger's level, set just below.
engine = create_async_engine(
    settings.async_database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_recycle=settings.db_pool_recycle_seconds,
    pool_pre_ping=True,
    echo=False,
)

# Controls whether individual SQL statements show up in the logs, driven by
# DB_ECHO_SQL in .env — the intended replacement for `echo=True` (see the
# comment above `engine`). `INFO` is the level SQLAlchemy's own statement
# logging uses; `WARNING` means those specific INFO-level records are
# filtered out before ever reaching a handler, effectively silencing them
# without touching any other logger's configuration.
logging.getLogger("sqlalchemy.engine").setLevel(logging.INFO if settings.db_echo_sql else logging.WARNING)

# --- Session factory ---------------------------------------------------------
# `async_sessionmaker` is a callable factory: `AsyncSessionLocal()` produces a
# new AsyncSession bound to our engine. Created once at import time; cheap,
# since it doesn't open a connection by itself.
#
#   expire_on_commit=False
#     By default, SQLAlchemy "expires" all objects after a commit — the next
#     attribute access on them triggers a fresh SELECT to reload the data.
#     That's a reasonable default for long-lived scripts, but in a web request
#     we typically commit and then immediately serialize the object into a
#     Pydantic response schema. If attributes were expired, that serialization
#     would silently trigger new (often failing, since the session may be
#     closing) queries. Setting this False means the object keeps its
#     already-loaded values after commit — exactly what we want for
#     "commit, then return the object in the response".
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,  # We flush explicitly in the repository layer — see base_repository.py.
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency that yields a database session scoped to one request.

    How FastAPI dependency injection uses this:
    A route or repository declares `db: AsyncSession = Depends(get_db)`.
    FastAPI calls this generator function, runs it up to the `yield`, and
    passes the yielded session into the function that depends on it. Once
    that function (and everything nested inside it, thanks to FastAPI's
    dependency resolution) finishes — successfully or with an exception —
    execution resumes *after* the yield here, so cleanup always happens.

    Why a try/except/finally around the yield:
      - On success: nothing special needed — the repository/service is
        responsible for calling `commit()` at the appropriate point (see
        base_repository.py for why commit belongs there, not here).
      - On an unhandled exception anywhere downstream: we roll back any
        partially-applied changes so a failed request never leaves the
        session (and thus a subsequent reuse of the connection) in a
        half-committed, inconsistent state.
      - Always: the session is closed, releasing its connection back to the
        pool so it can serve the next request.

    Common mistake this avoids: forgetting to close/rollback sessions, which
    leaks pooled connections until the pool is exhausted and every new
    request starts timing out waiting for a free connection.
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
