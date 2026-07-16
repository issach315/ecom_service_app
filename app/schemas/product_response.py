"""
Response schemas: everything the API sends BACK to a client for products.

Why this file exists
---------------------
See product_request.py's module docstring for why request/response schemas
are kept separate. The key thing this file adds: `model_config =
ConfigDict(from_attributes=True)`, which is what lets us convert a
SQLAlchemy `Product` ORM instance directly into this schema.
"""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.core.constants import ProductStatus


class ProductResponse(BaseModel):
    """
    The public shape of a Product returned by the API.

    Notice `deleted_at` is NOT included here, even though the column exists
    on the ORM model. Soft-deleted products are already excluded from every
    query a normal client can trigger (repositories filter `WHERE
    deleted_at IS NULL` — Step 8), so `deleted_at` would only ever be NULL
    in any response a client actually sees. Exposing a field that's always
    null is dead weight in the API contract — an internal implementation
    detail (how we perform deletion) leaking into the public response
    shape. If an admin "show deleted products" feature were added later,
    that would warrant its own explicit `ProductAdminResponse` schema
    rather than loosening this one.
    """

    model_config = ConfigDict(
        # This is what makes `ProductResponse.model_validate(some_orm_product)`
        # work: by default, Pydantic v2 only builds a model from a dict-like
        # object (`some_orm_product["name"]`). `from_attributes=True` tells
        # it to instead read `some_orm_product.name` as an attribute access,
        # which is how SQLAlchemy ORM instances actually expose their data.
        # (This setting is the Pydantic v2 rename of v1's `orm_mode = True`.)
        from_attributes=True,
    )

    id: int
    name: str
    description: str | None
    sku: str
    category: str
    brand: str
    price: Decimal
    quantity: int
    status: ProductStatus
    image_url: str | None
    created_at: datetime
    updated_at: datetime
