"""
Database-level pagination: turns a SQLAlchemy `Select` statement into a
`PaginationResult` using real SQL `LIMIT`/`OFFSET`, never Python list slicing.

Why this file exists
---------------------
The spec explicitly forbids `products[offset:limit]`-style pagination. Here's
why that matters, not just as a rule to follow: Python slicing requires the
FULL result set to already be loaded into application memory before you can
slice it — for a `products` table with 250 rows that's trivial, but the same
code at 5 million rows means every single list request loads 5 million rows
out of MySQL, serializes them into Python objects, just to keep 10 and throw
away the rest. That's a guaranteed production outage waiting to happen.
`LIMIT`/`OFFSET` pushes the "only give me these 10 rows" decision down into
the database engine itself, which uses indexes and storage-level
optimizations to skip the unwanted rows efficiently, and only 10 rows ever
cross the wire between MySQL and the application process.

How the SQL works
-------------------
For `page=3, page_size=10`, we compute `offset = (page - 1) * page_size = 20`
and run:

    SELECT ... FROM products WHERE <filters> ORDER BY <sort> LIMIT 10 OFFSET 20;

MySQL's query planner walks the ordered result set (using an index on the
ORDER BY column where available) and skips the first 20 matching rows,
returning the next 10. We ALSO need to know the total number of matching
rows (for `total_pages`/`has_next`), which LIMIT/OFFSET alone doesn't tell
us — that's what the separate `COUNT(*)` query below is for.
"""

from dataclasses import dataclass
from math import ceil
from typing import Generic, TypeVar

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

ItemT = TypeVar("ItemT")


@dataclass
class PaginationResult(Generic[ItemT]):
    """
    The result of paginating a query — plain ORM/model objects (`items`,
    e.g. a list of `Product` instances), not yet converted to response
    schemas. Converting to `ProductResponse` happens one layer up, in the
    service (Step 10) — this utility has no knowledge of API response
    shapes, only of pagination math, which keeps it reusable for any model.
    """

    items: list[ItemT]
    page: int
    page_size: int
    total_records: int
    total_pages: int
    has_next: bool
    has_previous: bool


async def paginate(
    session: AsyncSession,
    stmt: Select,
    *,
    page: int,
    page_size: int,
) -> PaginationResult:
    """
    Execute `stmt` as a paginated query and return both the page of results
    and the metadata needed to build a `PaginatedResponse`.

    `stmt` should already have any `WHERE` (filtering) and `ORDER BY`
    (sorting) clauses applied by the caller — this function only adds
    counting + LIMIT/OFFSET on top, so the same helper works for the plain
    "list all products" case and the "search/filter" case identically; the
    repository is responsible for building the filtered/sorted `stmt` first
    (see utils/filters.py and repositories/product_repository.py).

    Why two separate queries (count, then page) instead of one:
    A single query can't return both "the total number of matching rows"
    and "just these 10 rows" at the same time with plain LIMIT/OFFSET — the
    database would need to either scan everything anyway (defeating the
    point) or use a database-specific trick like `COUNT(*) OVER()` window
    functions. Two straightforward queries is simpler, fully portable across
    database backends, and easy to reason about — a legitimate optimization
    for a very high-traffic endpoint later, but not something to reach for
    before it's actually needed (YAGNI).
    """
    # --- Query 1: how many rows match, in total, ignoring LIMIT/OFFSET -----
    # `stmt.subquery()` reuses the exact same WHERE clause as the caller's
    # statement, so the count always matches what the paged query would
    # find — there is no risk of the count and the page disagreeing due to
    # filter logic being duplicated/out of sync somewhere.
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_records: int = (await session.execute(count_stmt)).scalar_one()

    # ceil(0 / page_size) is fine (== 0) - avoids a ZeroDivisionError style
    # edge case for an empty result set, and correctly reports 0 total pages.
    total_pages = ceil(total_records / page_size) if total_records > 0 else 0

    # --- Query 2: the actual page of rows -----------------------------------
    # `(page - 1) * page_size`: page is 1-indexed for API clients (page=1
    # means "the first page", not "skip one page"), but SQL OFFSET is
    # 0-indexed (OFFSET 0 means "don't skip anything"). This conversion is
    # the one piece of arithmetic every pagination implementation needs to
    # get right — an off-by-one here silently drops or duplicates a row of
    # results at every page boundary.
    offset = (page - 1) * page_size
    paged_stmt = stmt.limit(page_size).offset(offset)
    result = await session.execute(paged_stmt)
    items = list(result.scalars().all())

    return PaginationResult(
        items=items,
        page=page,
        page_size=page_size,
        total_records=total_records,
        total_pages=total_pages,
        has_next=page < total_pages,
        has_previous=page > 1,
    )
