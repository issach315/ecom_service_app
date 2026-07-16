"""
Shared FastAPI dependency providers — wires together the database session,
repository, and service for every route that needs them.

Why this file exists
---------------------
Every route in api/v1/products.py needs a `ProductService`. Without this
file, each route would have to write:

    session: AsyncSession = Depends(get_db)
    repository = ProductRepository(session)
    service = ProductService(repository)

...repeated in every single route function. That's not just repetitive —
it also means the "how do I build a ProductService" knowledge is smeared
across every route instead of living in one place. Here, we define that
construction ONCE as a dependency chain, and every route just writes:

    service: ProductService = Depends(get_product_service)

How dependency chaining works
--------------------------------
`get_product_repository` itself depends on `get_db` (via `Depends(get_db)`
as its own parameter's default). `get_product_service` depends on
`get_product_repository` the same way. When a route declares
`Depends(get_product_service)`, FastAPI resolves the ENTIRE chain
automatically: it calls `get_db()` first (getting a fresh per-request
session), passes that into `get_product_repository()`, passes THAT into
`get_product_service()`, and finally injects the fully-constructed service
into the route. This is why none of our services or repositories ever
import FastAPI, or know they're running inside a web request — dependency
injection assembles them from the outside.

FastAPI also caches each dependency's result for the lifetime of a single
request by default (`use_cache=True`) — if two different route parameters
both depended on `get_db`, it would only be called once per request, not
twice. We don't rely on that behavior here, but it's worth knowing:
dependencies are not "called fresh every time they're referenced," they're
"called once per request, per unique dependency."
"""

from botocore.client import BaseClient
from fastapi import Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import get_redis
from app.core.database import get_db
from app.core.storage import get_s3_client
from app.repositories.image_storage import ImageStorage
from app.repositories.product_cache import ProductCache
from app.repositories.product_repository import ProductRepository
from app.services.product_service import ProductService


def get_product_repository(session: AsyncSession = Depends(get_db)) -> ProductRepository:
    """Build a `ProductRepository` bound to this request's database session."""
    return ProductRepository(session)


def get_product_cache(redis_client: Redis | None = Depends(get_redis)) -> ProductCache | None:
    """
    Build a `ProductCache` bound to the shared Redis client, or `None` when
    `redis_client` itself is `None` — i.e. caching is disabled
    (`CACHE_ENABLED=false`) or the dependency has been overridden (tests).
    `ProductService` treats a `None` cache as "run in DB-only mode".
    """
    if redis_client is None:
        return None
    return ProductCache(redis_client)


def get_image_storage(client: BaseClient | None = Depends(get_s3_client)) -> ImageStorage | None:
    """
    Build an `ImageStorage` bound to the shared boto3 client, or `None` when
    `client` itself is `None` — i.e. bucket storage is disabled
    (`S3_ENABLED=false`) or the dependency has been overridden (tests).
    `ProductService.upload_product_image` raises a clean 503 when this is `None`.
    """
    if client is None:
        return None
    return ImageStorage(client)


def get_product_service(
    repository: ProductRepository = Depends(get_product_repository),
    cache: ProductCache | None = Depends(get_product_cache),
    image_storage: ImageStorage | None = Depends(get_image_storage),
) -> ProductService:
    """Build a `ProductService` bound to this request's repository and (optional) cache/image storage."""
    return ProductService(repository, cache, image_storage)
