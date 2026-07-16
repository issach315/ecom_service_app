"""
S3-compatible object storage client setup (Railway Bucket, or any other
S3-compatible provider) and the `get_s3_client` FastAPI dependency.

Why this file exists
---------------------
Mirrors core/cache.py's role for Redis: this is the one place that knows
how to build the boto3 client, so nothing else in the app imports `boto3`
directly or knows the endpoint/credentials.

Why a plain sync `boto3` client, offloaded per-call via `run_in_threadpool`
(see repositories/image_storage.py), instead of an async client like
`aioboto3`: boto3 is the standard, most-documented AWS SDK for Python, and
this app only ever makes ONE blocking network call per image upload — an
infrequent, user-initiated action, not a hot path issued on every request
the way MySQL/Redis calls are. `run_in_threadpool` (the same mechanism
FastAPI itself uses to run sync route functions without blocking the event
loop) is enough here without pulling in a second, less mature async AWS SDK
for a single call site.
"""

import boto3
from botocore.client import BaseClient

from app.core.config import get_settings

settings = get_settings()

# Created once at import time, same lifecycle as `engine`/`redis_client` in
# core/database.py and core/cache.py. `None` when S3_ENABLED=false, so the
# rest of the app can run (and be tested) with zero bucket configuration.
s3_client: BaseClient | None = (
    boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key.get_secret_value(),
        region_name=settings.s3_region,
    )
    if settings.s3_enabled
    else None
)


async def get_s3_client() -> BaseClient | None:
    """FastAPI dependency exposing the shared boto3 S3 client, or None when S3_ENABLED=false."""
    return s3_client
