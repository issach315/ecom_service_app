"""
Async Redis client setup and the `get_redis` FastAPI dependency.

Why this file exists
---------------------
Mirrors core/database.py's role for MySQL, but for the cache: this is the
one place that knows how to build a Redis connection, so nothing else in
the app imports `redis` directly or knows the connection URL.

Why NOT a per-request session, unlike `get_db`
--------------------------------------------------
`core/database.py` hands out a FRESH `AsyncSession` per request because
SQLAlchemy sessions carry request-scoped state (a unit of work, an identity
map) that must never be shared between concurrent requests. redis-py's
async client has no such state — `redis.asyncio.Redis` already manages its
own internal connection pool and is explicitly designed to be created once
and shared across the whole application, handing out pooled connections
per-command internally. Creating a new client per request here would just
mean creating (and never reusing) a new connection pool per request —
strictly worse, not safer.

Why caching is allowed to fail open
--------------------------------------
Redis is a performance optimization sitting in front of MySQL, the actual
source of truth — it is NOT allowed to become a new single point of
failure for an API that worked fine without a cache at all. `cache_enabled`
is a config-level kill switch (see core/config.py); on top of that,
`repositories/product_cache.py` wraps every individual Redis call so a
connection error there degrades a request to "slower, straight from
MySQL" rather than crashing it.
"""

import logging

import redis.asyncio as redis

from app.core.config import get_settings

settings = get_settings()
logger = logging.getLogger(__name__)

# Created once at import time, same lifecycle as `engine` in
# core/database.py. `decode_responses=True`: we only ever store/retrieve
# our own JSON text in this cache, so decoding bytes -> str here saves
# every caller in product_cache.py from doing it themselves. Short
# connect/socket timeouts (in seconds) keep a Redis outage from making
# every request wait a long time before falling back to the database.
redis_client: redis.Redis | None = (
    redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    if settings.cache_enabled
    else None
)


async def get_redis() -> redis.Redis | None:
    """
    FastAPI dependency exposing the shared Redis client.

    Returns `None` when caching is disabled (`CACHE_ENABLED=false`) —
    downstream, `api/dependencies.get_product_cache` turns that `None` into
    "don't build a ProductCache at all", so `ProductService` transparently
    runs in DB-only mode. Tests override this dependency directly (see
    tests/conftest.py) to keep the test suite fast and independent of
    whether a real Redis is running.
    """
    return redis_client


async def close_redis() -> None:
    """Release Redis's pooled connections cleanly on application shutdown — called from main.py's lifespan."""
    if redis_client is not None:
        await redis_client.aclose()
