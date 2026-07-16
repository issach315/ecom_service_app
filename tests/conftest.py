"""
Shared pytest fixtures: a dedicated test database, per-test transactional
isolation, and an HTTP client wired to use that isolated session.

Why this file exists
---------------------
`conftest.py` is pytest's special "shared fixtures" filename — anything
defined here is automatically available to every test file in this
directory (and subdirectories) without an explicit import. Centralizing
database/client setup here means individual test files (test_product_api.py)
can stay focused purely on "what am I testing", not "how do I get a
database connection".

Why a SEPARATE test database, not the dev `ecommerce_db`
------------------------------------------------------------
Running tests against the same database you're developing against is a
classic mistake: a test that creates/deletes rows would corrupt real
development data, and running tests twice back-to-back could behave
differently depending on what leftover data the first run created. We
create (and, at the end of the whole test session, drop) a dedicated
`<database>_test` database instead — tests get a completely known, clean
environment every single run, and can never touch data you're looking at
in a MySQL client during development.

Why per-test SAVEPOINT-based isolation, not TRUNCATE between tests
------------------------------------------------------------------------
Each test gets its own database connection wrapped in an outer transaction.
Test code (via the service/repository layers) calls `session.commit()`
normally — but because the session is configured with
`join_transaction_mode="create_savepoint"`, those commits only commit an
inner SAVEPOINT, never the real outer transaction. After the test finishes,
we roll back the OUTER transaction, which undoes everything the test did,
no matter how many times application code called `commit()` along the way.
This is faster than re-truncating tables between every test, and doesn't
require test code or application code to behave any differently than it
does in production.
"""

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.dependencies import get_image_storage
from app.core.cache import get_redis
from app.core.config import get_settings
from app.core.database import get_db
from app.main import create_app
from app.models.base import Base

settings = get_settings()

_TEST_DB_NAME = f"{settings.mysql_database}_test"
_password = settings.mysql_password.get_secret_value()
# A connection URL with NO database name in the path — used only for the
# admin-level "CREATE DATABASE" / "DROP DATABASE" statements, which can't
# target a specific database they're not yet connected to.
_SERVER_URL = f"mysql+aiomysql://{settings.mysql_user}:{_password}@{settings.mysql_host}:{settings.mysql_port}/"
_TEST_DATABASE_URL = f"{_SERVER_URL}{_TEST_DB_NAME}"


@pytest_asyncio.fixture(scope="session")
async def test_engine() -> AsyncGenerator[AsyncEngine, None]:
    """
    Session-scoped (created once for the entire test run, not once per
    test): (re)create the test database from scratch, build its schema
    directly from our ORM models, yield an engine bound to it, then drop
    the whole database when the test session ends.

    Why `Base.metadata.create_all()` here instead of running Alembic
    migrations: tests care about "does the CURRENT model definition work
    correctly", not "does the migration history correctly reproduce that
    schema" — those are two different concerns. `create_all()` builds the
    schema directly and instantly from the models, which is what we want
    for fast, frequent test runs. Verifying the migration chain itself
    (that `alembic upgrade head` on a truly empty database succeeds and
    matches the models) is a separate, valuable check — appropriate for a
    CI pipeline step (`alembic upgrade head` against a scratch database),
    not something every local test run needs to redo.
    """
    admin_engine = create_async_engine(_SERVER_URL, isolation_level="AUTOCOMMIT")
    async with admin_engine.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS `{_TEST_DB_NAME}`"))
        await conn.execute(text(f"CREATE DATABASE `{_TEST_DB_NAME}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"))
    await admin_engine.dispose()

    # `poolclass=NullPool`: tests open relatively few connections compared
    # to a running server, and NullPool (no pooling — every connection is
    # closed immediately when returned) avoids any pooled-connection state
    # leaking between test runs. A connection pool's main benefit (reuse
    # under sustained concurrent load) isn't relevant to a test suite.
    engine = create_async_engine(_TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield engine

    await engine.dispose()
    admin_engine = create_async_engine(_SERVER_URL, isolation_level="AUTOCOMMIT")
    async with admin_engine.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS `{_TEST_DB_NAME}`"))
    await admin_engine.dispose()


@pytest_asyncio.fixture
async def db_session(test_engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    """
    Function-scoped (fresh for EVERY test function): one connection, one
    outer transaction, one session bound to it in SAVEPOINT mode. See this
    file's module docstring for why this gives every test a clean,
    isolated database state without needing to wipe tables manually.
    """
    connection = await test_engine.connect()
    outer_transaction = await connection.begin()
    session = AsyncSession(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    yield session

    await session.close()
    await outer_transaction.rollback()
    await connection.close()


class FakeImageStorage:
    """
    Test double for `ImageStorage` (app/repositories/image_storage.py) —
    records uploads/deletes in an in-memory dict/list, touches no real
    network or bucket. Mirrors why `get_redis` is overridden to `None`
    below: the test suite must stay fast and deterministic regardless of
    whether a real S3-compatible bucket is configured (`S3_ENABLED` in
    the environment running these tests).

    Unlike the Redis override, this fake still DOES something (rather than
    resolving to `None`) so tests can exercise and assert on the full
    upload success path, not just the "storage unavailable" 503 path.
    """

    def __init__(self) -> None:
        self.uploaded: dict[str, bytes] = {}
        self.deleted_urls: list[str] = []

    async def upload(self, key: str, content: bytes, content_type: str) -> str:
        self.uploaded[key] = content
        return f"https://fake-bucket.test/{key}"

    async def delete_by_url(self, url: str) -> None:
        self.deleted_urls.append(url)


@pytest.fixture
def image_storage() -> FakeImageStorage:
    """Function-scoped fake, shared with whichever `client` fixture a test also requests (see the `client` fixture below)."""
    return FakeImageStorage()


@pytest_asyncio.fixture
async def client(db_session: AsyncSession, image_storage: FakeImageStorage) -> AsyncGenerator[AsyncClient, None]:
    """
    An `httpx.AsyncClient` that sends requests directly into our FastAPI
    app in-process (via `ASGITransport` — no real network socket, no real
    running server needed), with the app's `get_db` dependency overridden
    to always hand out THIS test's isolated `db_session`.

    `app.dependency_overrides`: FastAPI's built-in mechanism for exactly
    this purpose — replacing a dependency with a different implementation
    for tests, without touching a single line of application code. The
    override is a dict keyed by the original dependency function, so
    anywhere `Depends(get_db)` appears (directly, or transitively through
    `get_product_repository`/`get_product_service`), FastAPI substitutes
    our override instead.
    """
    app = create_app()

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db

    # Also override `get_redis` to always return None, regardless of
    # CACHE_ENABLED/REDIS_URL in the environment running these tests. This
    # keeps the suite fast and deterministic (no dependency on a real Redis
    # being reachable) and exercises the same DB-only code path
    # ProductService falls back to whenever caching is unavailable — see
    # api/dependencies.get_product_cache and core/cache.get_redis.
    async def _override_get_redis() -> None:
        return None

    app.dependency_overrides[get_redis] = _override_get_redis

    # Same idea for image storage: every route that resolves a
    # `ProductService` gets this test's `FakeImageStorage` instead of a real
    # boto3-backed `ImageStorage`, regardless of `S3_ENABLED` in the
    # environment running these tests.
    async def _override_get_image_storage() -> FakeImageStorage:
        return image_storage

    app.dependency_overrides[get_image_storage] = _override_get_image_storage

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client

    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    """Restrict pytest-asyncio/anyio-based async fixtures to the asyncio backend only (not also trio)."""
    return "asyncio"
