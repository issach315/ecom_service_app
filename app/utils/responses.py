"""
A tiny helper for building the standard `{"success": true, "message": ...,
"data": ...}` envelope (schemas/common.py's `APIResponse`) consistently
across every route.

Why this file exists
---------------------
Without it, every route in api/v1/products.py would repeat
`APIResponse(success=True, message="...", data=...)` — not a lot of
repetition individually, but multiplied across every endpoint it's the kind
of small duplication that drifts over time (one route capitalizes
differently, another forgets the `success=True`). One helper, one place to
change the envelope's construction later.

Why this returns a plain `APIResponse` object rather than a `JSONResponse`:
FastAPI route functions should return Pydantic models (or plain dicts) and
let FastAPI's own response pipeline handle serialization — this integrates
with `response_model` for OpenAPI docs and lets FastAPI set headers/content-type
correctly. Building a `JSONResponse` manually (as the exception handlers in
exceptions/handlers.py do) is appropriate THERE because exception handlers
run outside the normal route return pipeline — but inside a route, returning
the model directly is the idiomatic FastAPI pattern.
"""

from typing import TypeVar

from app.schemas.common import APIResponse

DataT = TypeVar("DataT")


def success_response(data: DataT, message: str = "Success") -> APIResponse[DataT]:
    """Build a standard success envelope. `success` is always True here — for errors, see exceptions/error_response.py."""
    return APIResponse[DataT](success=True, message=message, data=data)
