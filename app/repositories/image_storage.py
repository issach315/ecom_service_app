"""
Object storage operations for product images, backed by an S3-compatible
bucket (Railway Bucket).

Why this file exists
---------------------
Same role as `product_cache.py`, but for the bucket instead of Redis:
`ProductService` talks to this class, never to `boto3`/`botocore` directly,
so "how do we store/delete an image" stays independent of "what business
rule triggers an upload".

Upload failures are NOT swallowed
-------------------------------------
Unlike `ProductCache` (a read optimization that must fail open), a failed
`upload()` here IS the operation the client asked for — there's no
fallback. `upload()` therefore lets `botocore.exceptions.ClientError` /
`BotoCoreError` propagate straight up; `exceptions/handlers.py` registers a
global handler for both that turns them into a clean 502 response, the same
pattern already used for SQLAlchemy's `IntegrityError` in this project.

`delete()`, by contrast, is only ever used for best-effort cleanup of a
now-orphaned OLD image after a successful re-upload — the new image is
already live at that point, so a delete failure just means one unused
object lingers in the bucket. It's caught and logged rather than raised.
"""

import logging

from botocore.client import BaseClient
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings

settings = get_settings()
logger = logging.getLogger(__name__)


class ImageStorage:
    """Upload/delete helper for product images. Bound to the shared boto3 client (see core/storage.py)."""

    def __init__(self, client: BaseClient) -> None:
        self.client = client

    async def upload(self, key: str, content: bytes, content_type: str) -> str:
        """Upload `content` to `key` in the configured bucket and return its public URL."""
        await run_in_threadpool(
            self.client.put_object,
            Bucket=settings.s3_bucket_name,
            Key=key,
            Body=content,
            ContentType=content_type,
        )
        return f"{settings.s3_public_url_base.rstrip('/')}/{key}"

    async def delete_by_url(self, url: str) -> None:
        """
        Best-effort delete of a previously-uploaded image, given its public
        URL. Logs and swallows any failure — see module docstring.
        """
        prefix = f"{settings.s3_public_url_base.rstrip('/')}/"
        if not url.startswith(prefix):
            # Doesn't look like it came from this bucket's current public
            # URL base (e.g. `S3_PUBLIC_URL_BASE` changed since it was
            # uploaded) — nothing we can safely derive a key from.
            logger.warning("Skipping delete for image URL outside the configured bucket base: %s", url)
            return

        key = url.removeprefix(prefix)
        try:
            await run_in_threadpool(self.client.delete_object, Bucket=settings.s3_bucket_name, Key=key)
        except Exception as exc:  # noqa: BLE001 - deliberately broad, see module docstring
            logger.warning("Failed to delete orphaned image (key=%s): %s", key, exc)
