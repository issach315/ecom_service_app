"""
Shared, reusable Pydantic schemas: the standard response envelope and the
generic pagination wrapper.

Why this file exists
---------------------
The spec requires two response shapes to be consistent across every single
endpoint in the API:

  1. Every response is wrapped in {"success", "message", "data"}.
  2. Every *list* response's `data` is itself a page object:
     {"items", "page", "page_size", "total_records", "total_pages",
      "has_next", "has_previous"}.

If we redefined these shapes in every route file, we'd inevitably drift —
one endpoint spells a field "totalRecords", another "total_records". Defining
them ONCE as generic schemas and reusing them everywhere is the DRY
principle applied to API contracts, not just application logic.

How Python generics work here
------------------------------
`TypeVar` + `Generic[DataT]` let us write `APIResponse[ProductResponse]` in
one route and `APIResponse[PaginatedResponse[ProductResponse]]` in another,
while FastAPI's OpenAPI schema generation still produces a fully specific,
accurate schema for each endpoint — client codegen tools see the real
shape, not `data: Any`.
"""

from typing import Generic, TypeVar

from pydantic import BaseModel

# `DataT` is a placeholder type — think of it as a function parameter, but
# for types instead of values. `APIResponse[int]` substitutes `int` for
# every `DataT` below; `APIResponse[ProductResponse]` substitutes that
# instead. This is exactly how `list[str]` vs `list[int]` works in the
# standard library — we're defining our own generic container the same way.
DataT = TypeVar("DataT")


class PaginatedResponse(BaseModel, Generic[DataT]):
    """
    A single "page" of results from a LIMIT/OFFSET query.

    This shape is deliberately generic over `DataT` (the item type) so the
    exact same class serves `PaginatedResponse[ProductResponse]` today and
    `PaginatedResponse[OrderResponse]` if/when an Order entity is added
    later — the pagination math and field names never need to be
    reimplemented per-entity.

    The actual LIMIT/OFFSET query and the arithmetic that produces these
    field values live in `utils/pagination.py` — this class only describes
    the *shape* of the result, not how it's computed.
    """

    items: list[DataT]
    page: int
    page_size: int
    total_records: int
    total_pages: int
    has_next: bool
    has_previous: bool


class APIResponse(BaseModel, Generic[DataT]):
    """
    The standard envelope every endpoint in this API responds with.

    Why wrap every response instead of returning bare JSON objects/arrays:
    a consistent envelope means every API consumer (frontend, mobile app,
    another backend service) can write ONE piece of client-side logic to
    check `success` and read `message`/`data`, instead of every endpoint
    having a subtly different success/error shape. It also gives us a
    natural place to put a friendly message ("Product created successfully")
    without inventing a different mechanism per endpoint.

    `data` defaults to `None` so this same class works for endpoints with no
    payload to return (e.g. we could use it for a 204-adjacent confirmation
    message), though most of our endpoints will populate it.
    """

    success: bool
    message: str
    data: DataT | None = None
