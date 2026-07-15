"""
The standard error response schema, returned by every exception handler.

Why this file exists
---------------------
Just like `schemas/common.py` defines ONE success envelope reused by every
endpoint, this defines ONE error envelope reused by every exception handler
in handlers.py — so a 404 from "product not found" and a 422 from
"validation failed" and a 500 from "unexpected server error" all come back
in exactly the same shape, differing only in the field values.
"""

from datetime import datetime, timezone

from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    """
    Consistent error body:

        {
            "success": false,
            "message": "Product not found",
            "error_code": "PRODUCT_NOT_FOUND",
            "timestamp": "2026-07-15T15:20:00.123456+00:00",
            "path": "/api/v1/products/10",
            "details": null
        }

    `success` is always `False` here — it exists (rather than relying on
    HTTP status code alone) because some API clients inspect the JSON body
    before checking the status code, and because it makes the envelope
    shape symmetric with `APIResponse` (schemas/common.py), which always has
    `success: True`. A client can safely branch on `body.success` alone
    without needing separate logic paths for "did I get an APIResponse or
    an ErrorResponse back".
    """

    success: bool = False
    message: str
    error_code: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    path: str

    # Not in the original spec's example, but added as a backward-compatible
    # extension: structured, field-level validation errors (populated only
    # for 422 responses — see handlers.py's validation handler). Defaulting
    # to `None` means every other error type's response body looks exactly
    # like the spec's example, while validation errors get the extra detail
    # a frontend form actually needs to highlight *which* field was invalid.
    details: list[dict] | None = None
