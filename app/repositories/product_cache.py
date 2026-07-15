"""
Cache-aside read cache for products, backed by Redis.

Why this file exists
---------------------
`ProductRepository` (product_repository.py) is the source of truth — it
always talks to MySQL. This class sits next to it as an optional fast path
for reads: `ProductService` checks here first, and only falls through to
the repository on a miss. Splitting it out (rather than folding Redis
calls directly into `ProductRepository`) keeps "how do we read/write
MySQL" and "how do we read/write the cache" as two independent concerns —
either one can change (a different cache backend, a different DB) without
touching the other.

Design: cache-aside (a.k.a. lazy loading)
---------------------------------------------
  - READ: check the cache first; on a miss, read the database and populate
    the cache for next time.
  - WRITE: never write fresh data INTO the cache. Instead, invalidate
    whatever's cached so the *next* read repopulates it from the database.
    Writing computed data directly into the cache on every mutation is a
    common source of cache/DB drift bugs — it only takes one write path
    that forgets to update the cache for the two to disagree silently.

Why list results are invalidated by VERSION, not by key
-------------------------------------------------------------
A single product write can affect an unbounded number of different cached
list pages — any filter/sort/page combination whose results happen to
include that product. Finding and deleting exactly the affected keys would
need either an expensive Redis KEYS/SCAN over every list key on every
write, or tracking which products appear on which cached page (complex,
and still racy under concurrent writes). Instead, every list cache key
embeds a version number read from one Redis counter (`products:list:version`).
A write just increments that counter: old keys are never looked up again
(the very next list request computes a *new* key using the new version)
and simply expire on their own TTL, unread. This trades a little "wasted"
memory for orphaned entries (bounded by TTL) for O(1) invalidation that
doesn't depend on knowing which pages were affected.

Fail-open on Redis errors
----------------------------
Every method below catches `RedisError` and logs a warning instead of
letting it propagate — see core/cache.py's module docstring for why
caching must never turn into a new way for this API to return a 500.
"""

import hashlib
import json
import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.schemas.product_request import ProductFilterParams

settings = get_settings()
logger = logging.getLogger(__name__)

_PRODUCT_KEY_PREFIX = "product"
_LIST_KEY_PREFIX = "products:list"
_LIST_VERSION_KEY = "products:list:version"


class ProductCache:
    """Cache-aside helper for Product reads. Safe to call even if Redis is unreachable — every method fails open."""

    def __init__(self, redis_client: Redis) -> None:
        self.redis = redis_client

    @staticmethod
    def _product_key(product_id: int) -> str:
        return f"{_PRODUCT_KEY_PREFIX}:{product_id}"

    # --- Single product ------------------------------------------------------

    async def get_product(self, product_id: int) -> dict | None:
        """Return the cached product as a plain dict (JSON-decoded), or None on a miss/error."""
        try:
            raw = await self.redis.get(self._product_key(product_id))
        except RedisError as exc:
            logger.warning("Redis GET failed for product %s: %s", product_id, exc)
            return None
        return json.loads(raw) if raw is not None else None

    async def set_product(self, product_id: int, data: dict) -> None:
        """Cache a product's data (already `mode="json"`-serializable, e.g. from `ProductResponse.model_dump(mode="json")`)."""
        try:
            await self.redis.set(
                self._product_key(product_id),
                json.dumps(data),
                ex=settings.cache_product_ttl_seconds,
            )
        except RedisError as exc:
            logger.warning("Redis SET failed for product %s: %s", product_id, exc)

    async def invalidate_product(self, product_id: int) -> None:
        """Drop a single product's cache entry — called after any update/delete of that product."""
        try:
            await self.redis.delete(self._product_key(product_id))
        except RedisError as exc:
            logger.warning("Redis DELETE failed for product %s: %s", product_id, exc)

    # --- Product lists (list/filter/search/sort/paginate) --------------------

    async def _current_list_version(self) -> int:
        try:
            version = await self.redis.get(_LIST_VERSION_KEY)
        except RedisError as exc:
            logger.warning("Redis GET failed for list version: %s", exc)
            return 0
        return int(version) if version is not None else 0

    async def build_list_key(self, filters: ProductFilterParams) -> str:
        """
        Deterministic cache key for one specific filter/sort/page combination,
        namespaced by the current list version (see module docstring).

        `sort_keys=True` on a `mode="json"` dump: two `ProductFilterParams`
        instances describing the same query always serialize to identical
        bytes regardless of internal field order, so identical requests
        reliably hit the same key. The payload is hashed (not used as the
        key verbatim) purely to keep key length bounded — an arbitrary
        `keyword=` search string would otherwise produce a very long key.
        """
        version = await self._current_list_version()
        payload = json.dumps(filters.model_dump(mode="json"), sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return f"{_LIST_KEY_PREFIX}:v{version}:{digest}"

    async def get_list(self, cache_key: str) -> dict | None:
        try:
            raw = await self.redis.get(cache_key)
        except RedisError as exc:
            logger.warning("Redis GET failed for %s: %s", cache_key, exc)
            return None
        return json.loads(raw) if raw is not None else None

    async def set_list(self, cache_key: str, data: dict) -> None:
        try:
            await self.redis.set(cache_key, json.dumps(data), ex=settings.cache_list_ttl_seconds)
        except RedisError as exc:
            logger.warning("Redis SET failed for %s: %s", cache_key, exc)

    async def bump_list_version(self) -> None:
        """Invalidate every cached list page in O(1) — see module docstring for why this beats deleting keys individually."""
        try:
            await self.redis.incr(_LIST_VERSION_KEY)
        except RedisError as exc:
            logger.warning("Redis INCR failed for list version: %s", exc)
