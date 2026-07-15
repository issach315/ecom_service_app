"""
Request schemas: everything a client can send TO the API for products.

Why this file exists (and why it's separate from product_response.py)
-----------------------------------------------------------------------
Input and output are different concerns with different validation rules.
A create request must never include `id` (the database assigns it) or
`created_at` (the server decides it) — but a response MUST include them.
Splitting request/response schemas into separate files (and separate
classes, even where fields overlap) makes each schema's purpose
unambiguous at a glance, and means loosening a response field's validation
can never accidentally loosen what clients are allowed to send.
"""

from decimal import Decimal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.constants import ProductSortField, ProductStatus, SortDirection


class ProductCreateRequest(BaseModel):
    """
    Payload for `POST /products`.

    Every constraint here is enforced by Pydantic BEFORE our code ever
    runs — if validation fails, FastAPI automatically returns a 422 with a
    detailed error body naming exactly which field failed and why. This is
    the first of two validation layers in this app: Pydantic catches
    *shape* problems (wrong type, out of range, missing field); the service
    layer (Step 10) catches *business rule* problems that need a database
    lookup, like "this SKU is already taken by another product".
    """

    # `Field(..., min_length=1)`: the `...` (Ellipsis) marks the field as
    # required — there is no default, so omitting it in the request body is
    # a 422. `min_length=1` additionally rejects an empty string "" — required
    # because without it, `""` would satisfy "field is present" while still
    # being a meaningless product name.
    name: str = Field(..., min_length=1, max_length=255, description="Product name")
    description: str | None = Field(None, description="Optional long-form product description")
    sku: str = Field(..., min_length=1, max_length=64, description="Stock Keeping Unit — must be unique")
    category: str = Field(..., min_length=1, max_length=100)
    brand: str = Field(..., min_length=1, max_length=100)

    # `gt=0` (greater than, strictly) enforces "Price > 0" from the spec at
    # the schema level — a request with price=0 or a negative price never
    # even reaches the service/repository layers.
    price: Decimal = Field(..., gt=0, description="Unit price; must be greater than 0")

    # `ge=0` (greater than or equal) enforces "Quantity >= 0" — zero is a
    # valid quantity (out of stock), negative is not.
    quantity: int = Field(0, ge=0, description="Units in stock")

    status: ProductStatus = Field(default=ProductStatus.ACTIVE)

    @field_validator("name", "sku", "category", "brand")
    @classmethod
    def strip_and_reject_blank(cls, value: str) -> str:
        """
        Trim surrounding whitespace and reject strings that are blank after
        trimming (e.g. "   ").

        Why this is needed in addition to `min_length=1`: `min_length`
        counts raw characters, so a client sending `"   "` (three spaces)
        passes `min_length=1` but is not a meaningful value. This is a
        classic validation gap — always trim before length-checking
        user-supplied text fields.
        """
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ProductUpdateRequest(BaseModel):
    """
    Payload for `PUT /products/{id}`.

    Design choice: this mirrors `ProductCreateRequest`'s required fields
    (a client must resend the full resource state) rather than making every
    field optional. This is the correct semantic for `PUT` per the HTTP
    spec — PUT means "replace this resource with exactly this
    representation". A partial-update endpoint (`PATCH`, where every field
    is Optional and only provided fields are changed) is a legitimate and
    common alternative, but wasn't part of the requested endpoint set;
    it's a natural next feature to add later using the same layered
    pattern, without touching this class.
    """

    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(None)
    sku: str = Field(..., min_length=1, max_length=64)
    category: str = Field(..., min_length=1, max_length=100)
    brand: str = Field(..., min_length=1, max_length=100)
    price: Decimal = Field(..., gt=0)
    quantity: int = Field(..., ge=0)
    status: ProductStatus = Field(...)

    @field_validator("name", "sku", "category", "brand")
    @classmethod
    def strip_and_reject_blank(cls, value: str) -> str:
        """Same rule as ProductCreateRequest — see that docstring."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ProductFilterParams(BaseModel):
    """
    Query-parameter filters for `GET /products` (list/search/filter/sort/paginate
    all share one endpoint, distinguished by which query params are present).

    This is NOT used as a request body — FastAPI will bind these as query
    parameters automatically because of how it's used in the route
    signature (`Depends()` with each field individually, wired up in
    api/v1/products.py). Defining them as one Pydantic model here — rather
    than eight separate function parameters in the route — keeps validation
    logic (like the price_min/price_max cross-field check below) in one
    reusable, independently testable place.
    """

    category: str | None = Field(None, description="Exact match on category")
    brand: str | None = Field(None, description="Exact match on brand")
    status: ProductStatus | None = Field(None, description="Exact match on status")
    price_min: Decimal | None = Field(None, ge=0, description="Minimum price (inclusive)")
    price_max: Decimal | None = Field(None, ge=0, description="Maximum price (inclusive)")
    keyword: str | None = Field(
        None, min_length=1, description="Case-insensitive search across name, description, sku"
    )

    # Pagination
    page: int = Field(1, ge=1, description="1-indexed page number")
    page_size: int = Field(10, ge=1, le=100, description="Items per page (max 100)")

    # Sorting
    sort_by: ProductSortField = Field(ProductSortField.CREATED_AT, description="Column to sort by")
    order: SortDirection = Field(SortDirection.DESC, description="Sort direction")

    @model_validator(mode="after")
    def validate_price_range(self) -> "ProductFilterParams":
        """
        Cross-field validation: price_min must not exceed price_max.

        Why `model_validator(mode="after")` instead of `field_validator`:
        a `field_validator` only ever sees ONE field's value in isolation —
        it has no way to compare `price_min` against `price_max`, since
        they're different fields. `model_validator(mode="after")` runs once
        every individual field has already passed its own validation,
        giving us access to `self` (the fully-built model) to check
        relationships BETWEEN fields.
        """
        if self.price_min is not None and self.price_max is not None:
            if self.price_min > self.price_max:
                raise ValueError("price_min must not be greater than price_max")
        return self
