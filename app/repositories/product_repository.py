"""
Product-specific persistence logic: soft-delete-aware lookups, SKU
uniqueness checks, and filtered/sorted/paginated listing.

Why this file exists
---------------------
`BaseRepository` knows nothing about `deleted_at`, `sku` uniqueness, or
filtering — those are business concepts specific to Product. This class is
where "a soft-deleted product should behave as if it doesn't exist" gets
enforced at the query level, in exactly one place, so every caller
automatically gets that behavior for free instead of needing to remember to
add `WHERE deleted_at IS NULL` themselves every time.
"""

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.models.product import Product
from app.repositories.base_repository import BaseRepository
from app.schemas.product_request import ProductFilterParams
from app.utils.filters import apply_product_filters, apply_product_sorting
from app.utils.pagination import PaginationResult, paginate


class ProductRepository(BaseRepository[Product]):
    """Persistence operations for the `Product` entity."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Product)

    @staticmethod
    def _exclude_deleted(stmt: Select) -> Select:
        """
        Shared "not soft-deleted" condition, applied by every read method
        below. Centralized as one static method rather than repeated inline
        `.where(Product.deleted_at.is_(None))` calls, so the *one* rule that
        defines "what counts as an active product" can't drift between
        methods — e.g. someone adding a new query method later and
        forgetting this filter, silently returning deleted products.

        Why `.is_(None)` and not `== None`: SQL's `NULL` doesn't behave like
        a normal value under `=` (in SQL, `NULL = NULL` is not true — it's
        NULL/unknown), so `column == None` in SQLAlchemy is deliberately
        overridden to compile to `column IS NULL`. Both actually produce the
        correct SQL in modern SQLAlchemy, but `.is_(None)` is the explicit,
        readable form Python linters expect (`== None` trips a lint warning,
        since it looks like the classic Python mistake of comparing to None
        with `==` instead of `is`).
        """
        return stmt.where(Product.deleted_at.is_(None))

    async def get_by_id(self, product_id: int) -> Product | None:
        """
        Fetch one active (non-soft-deleted) product by ID.

        Overrides `BaseRepository.get_by_id` (which uses `session.get()`,
        a raw PK lookup with no way to add a WHERE condition) with an
        explicit `select()` statement, because we need the extra
        `deleted_at IS NULL` condition. This is a deliberate, narrow
        override — everything else in `BaseRepository` (add, delete,
        commit, refresh) is reused as-is.
        """
        stmt = self._exclude_deleted(select(Product).where(Product.id == product_id))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_sku(self, sku: str, *, exclude_product_id: int | None = None) -> Product | None:
        """
        Look up an active product by its SKU — used by the service layer to
        enforce SKU uniqueness before insert/update (see services/product_service.py).

        `exclude_product_id`: when checking uniqueness during an UPDATE,
        the product being updated legitimately "owns" its own current SKU
        — we need to ask "does any *other* product have this SKU?", not
        "does any product including this one have this SKU?" (which would
        always be true and make it impossible to update a product without
        changing its SKU). Passing the current product's ID here excludes
        it from the check.
        """
        stmt = self._exclude_deleted(select(Product).where(Product.sku == sku))
        if exclude_product_id is not None:
            stmt = stmt.where(Product.id != exclude_product_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_products(self, filters: ProductFilterParams) -> PaginationResult[Product]:
        """
        The single query method behind `GET /products` — filtering,
        searching, sorting, and pagination all compose here.

        Deliberately built as: start from a base statement -> layer on
        soft-delete exclusion -> layer on filters -> layer on sorting ->
        hand off to the generic `paginate()` utility. Each step is a pure
        function/method that takes a `Select` and returns a new `Select`
        (SQLAlchemy statements are immutable, so each step composes safely
        without side effects), making the final query easy to read as a
        pipeline rather than one giant nested query-building block.
        """
        stmt = self._exclude_deleted(select(Product))
        stmt = apply_product_filters(stmt, filters)
        stmt = apply_product_sorting(stmt, filters)
        return await paginate(self.session, stmt, page=filters.page, page_size=filters.page_size)

    async def create(self, product: Product) -> Product:
        """Insert a new product. Thin wrapper around BaseRepository.add — kept here so ProductRepository's public API is self-contained and reads naturally from the service layer's perspective."""
        return await self.add(product)

    async def update(self, product: Product) -> Product:
        """
        Persist changes to an already-loaded, already-attached `Product`
        instance.

        Notice there's no `UPDATE ... SET ...` statement being built here.
        This is one of the biggest practical advantages of an ORM's Unit of
        Work pattern: once an object has been loaded via this same
        `session` (e.g. the service layer called `get_by_id` first, then
        mutated `product.price = new_price`), SQLAlchemy has already been
        silently tracking every attribute change on that object. Calling
        `flush()` is enough for it to generate exactly the right `UPDATE`
        statement, touching only the columns that actually changed — we
        never have to manually enumerate which fields to update.
        """
        await self.session.flush()
        return product

    async def soft_delete(self, product: Product) -> None:
        """
        Soft-delete: stamp `deleted_at` with the current UTC time rather
        than issuing a `DELETE` statement.

        `datetime.now(timezone.utc)`, not `datetime.utcnow()`: `utcnow()`
        returns a "naive" datetime (no timezone attached) which is a
        well-known footgun — it's easy to accidentally compare/mix it with
        timezone-aware datetimes elsewhere and get silently wrong results.
        `datetime.now(timezone.utc)` produces an explicit, timezone-aware
        UTC timestamp, which is the current best practice.
        """
        product.deleted_at = datetime.now(timezone.utc)
        await self.session.flush()
