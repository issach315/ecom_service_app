"""
Builds the dynamic `WHERE` (filtering + keyword search) and `ORDER BY`
(sorting) clauses for product queries, from a `ProductFilterParams` schema.

Why this file exists
---------------------
`GET /products` needs to support an open-ended combination of filters —
category alone, brand alone, both together, plus optional price range and
keyword search, plus sorting — all through the SAME endpoint and the SAME
underlying query. Building that query is genuinely a distinct concern from
"how do I paginate a query" (utils/pagination.py) or "how do I talk to the
database" (repositories/) — isolating it here means the repository stays
readable (`stmt = apply_product_filters(stmt, filters)` instead of a wall of
inline `if` statements), and this logic can be unit tested by inspecting
the SQLAlchemy statement it builds, with no database connection required.
"""

from sqlalchemy import Select, or_
from sqlalchemy.sql.expression import ColumnElement

from app.core.constants import SortDirection
from app.models.product import Product
from app.schemas.product_request import ProductFilterParams


def apply_product_filters(stmt: Select, filters: ProductFilterParams) -> Select:
    """
    Conditionally chain `.where(...)` clauses onto `stmt` based on which
    filter fields were actually provided.

    Each `if` below only adds a condition when the corresponding field is
    not `None` — a client that only sends `?category=Mobile` gets a query
    with just one WHERE condition, not five conditions where four
    accidentally compare against NULL and exclude everything. This is the
    core mechanic of "optional" filtering with SQLAlchemy: conditions are
    additive and applied one at a time, only when relevant.

    SQLAlchemy statements are immutable — `stmt.where(...)` returns a NEW
    Select object rather than mutating `stmt` in place. That's why every
    line below re-assigns `stmt = stmt.where(...)` rather than just calling
    `.where()` and discarding the result — a common bug for anyone coming
    from a library where builder methods mutate `self`.
    """
    if filters.category is not None:
        stmt = stmt.where(Product.category == filters.category)

    if filters.brand is not None:
        stmt = stmt.where(Product.brand == filters.brand)

    if filters.status is not None:
        stmt = stmt.where(Product.status == filters.status)

    if filters.price_min is not None:
        stmt = stmt.where(Product.price >= filters.price_min)

    if filters.price_max is not None:
        stmt = stmt.where(Product.price <= filters.price_max)

    if filters.keyword is not None:
        stmt = stmt.where(_keyword_search_condition(filters.keyword))

    return stmt


def _keyword_search_condition(keyword: str) -> ColumnElement[bool]:
    """
    Build the `LIKE`-based keyword search condition across name,
    description, and sku.

    Why `%keyword%` (wildcards on both sides): the spec asks for a general
    keyword search, not a "starts with" search, so we need MySQL to match
    the keyword anywhere within each column's text.

    Why `.ilike()` (case-insensitive LIKE) instead of `.like()`: MySQL has
    no native `ILIKE` operator (that's a Postgres-ism), so SQLAlchemy's
    MySQL dialect compiles `.ilike()` down to a `LOWER(column) LIKE
    LOWER(pattern)` comparison automatically. We use it explicitly rather
    than relying on MySQL's default collation already being
    case-insensitive (`utf8mb4_general_ci`/`utf8mb4_unicode_ci` are, but a
    table could be created with a case-sensitive `_bin` collation) — being
    explicit here means search behavior doesn't silently depend on a
    database configuration detail someone might change later.

    Common mistake / production caveat worth knowing: a leading-wildcard
    LIKE (`%keyword%`) cannot use a standard B-tree index efficiently —
    MySQL still has to scan every row's text to check for a match, unlike
    `WHERE category = 'Mobile'` which uses the `ix_products_category`
    index directly. That's an acceptable, standard trade-off for this
    project's scale; a production system with millions of rows and heavy
    search traffic would typically move keyword search to a dedicated
    search engine (Elasticsearch/OpenSearch/MySQL FULLTEXT index) instead
    of a LIKE scan.
    """
    pattern = f"%{keyword}%"
    return or_(
        Product.name.ilike(pattern),
        Product.description.ilike(pattern),
        Product.sku.ilike(pattern),
    )


def apply_product_sorting(stmt: Select, filters: ProductFilterParams) -> Select:
    """
    Apply `ORDER BY <column> <ASC|DESC>` based on `filters.sort_by`/`filters.order`.

    Why we don't accept a raw column-name string from the client and do
    `getattr(Product, raw_string)` directly: that would let a client pass
    ANY attribute name that happens to exist on the model — including
    relationship attributes or internal fields never meant to be
    sort-able — and a typo'd or malicious value would either 500 or, worse,
    silently succeed in an unintended way. Instead, `filters.sort_by` is
    already typed as `ProductSortField` (see schemas/product_request.py),
    a Pydantic enum — FastAPI rejects any value outside
    {name, price, created_at} with a 422 *before* this function ever runs.
    `getattr` here is then safe, because its input is constrained to a
    known-good whitelist, not arbitrary client input.
    """
    column = getattr(Product, filters.sort_by.value)
    if filters.order == SortDirection.ASC:
        return stmt.order_by(column.asc())
    return stmt.order_by(column.desc())
