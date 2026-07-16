"""
Application-wide constants.

Why this file exists
---------------------
Scattering literal strings/numbers like "asc", 10, or "/api/v1" throughout the
codebase is a classic source of bugs: a typo in one file ("dsc" instead of
"desc") won't be caught by type checkers, and changing a default later means
hunting through every file that used the literal. By centralizing these
values as named constants, we get:

1. A single source of truth  — change MAX_PAGE_SIZE once, it's correct everywhere.
2. Typo protection            — `SortDirection.DESC` autocompletes; `"dsc"` does not.
3. Self-documenting code      — `page_size <= MAX_PAGE_SIZE` reads better than `page_size <= 100`.

Common mistake this avoids: sprinkling the same "magic string" (e.g. a status
value like "ACTIVE") across models, schemas, and services. If one file drifts
to "active" (lowercase), queries silently stop matching. Defining it once as
an Enum makes that class of bug impossible — Python won't let you construct
an invalid value.
"""

from enum import Enum


class ProductStatus(str, Enum):
    """
    Allowed values for Product.status.

    Inherits from `str` as well as `Enum` (a common Python pattern) so that
    the member behaves as a plain string at runtime (e.g. in SQL queries or
    JSON responses) while still giving us enum-level safety in Python code.
    SQLAlchemy and Pydantic both understand this pattern natively.
    """

    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    OUT_OF_STOCK = "OUT_OF_STOCK"
    DISCONTINUED = "DISCONTINUED"


class SortDirection(str, Enum):
    """Allowed values for the `order` query parameter on list/search endpoints."""

    ASC = "asc"
    DESC = "desc"


class ProductSortField(str, Enum):
    """
    Whitelist of columns clients are allowed to sort by.

    Why a whitelist instead of accepting any column name as a raw string:
    if we let clients pass an arbitrary string straight into an `order_by()`
    call, that's effectively an injection vector, and it also means a typo'd
    sort field fails silently or with a confusing internal error instead of
    a clean 422 Validation Error. FastAPI will reject any request with a
    `sort_by` value outside this enum automatically.
    """

    NAME = "name"
    PRICE = "price"
    CREATED_AT = "created_at"


# --- Pagination defaults -----------------------------------------------
# Centralized here so `schemas/common.py` (validation bounds) and
# `utils/pagination.py` (actual LIMIT/OFFSET math) always agree.
DEFAULT_PAGE_NUMBER = 1
DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 100  # Hard ceiling — prevents a client from requesting page_size=1000000
                     # and forcing the DB to scan/serialize an unbounded result set.

# --- API versioning ------------------------------------------------------
API_V1_PREFIX = "/api/v1"

# --- Product image uploads -------------------------------------------------
# A dict (not a set) so the service layer can look up the right file
# extension for the object key directly from the validated content type,
# rather than trusting a client-supplied filename's extension.
ALLOWED_IMAGE_CONTENT_TYPES: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB
