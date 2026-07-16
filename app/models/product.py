"""
The `Product` ORM model — maps directly to the `products` MySQL table.

Why this file exists
---------------------
This is the single source of truth for the shape of the `products` table.
Alembic will read this class (via `Base.metadata`) to autogenerate the
migration that actually creates the table in Step 5. No other file in this
project should ever construct raw SQL against this table — repositories
build SQLAlchemy queries against this class, and everything downstream
(services, API responses) works with `Product` instances or Pydantic
schemas derived from them.
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Enum, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.mysql import DATETIME as MySQLDateTime
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import ProductStatus
from app.models.base import Base, TimestampMixin


class Product(Base, TimestampMixin):
    """
    A sellable product in the catalog.

    Inherits `created_at`/`updated_at` from `TimestampMixin` (see
    models/base.py) — DRY in action, we don't redefine those columns here.
    """

    __tablename__ = "products"

    # --- Table-level constraints/indexes -----------------------------------
    # Defined here (rather than relying only on per-column `index=True`)
    # because composite/multi-column indexes and named constraints need to
    # be declared at the table level. Named explicitly (not left to
    # SQLAlchemy's auto-generated names) so that when Alembic generates a
    # migration, the resulting SQL is predictable and the same index name
    # is used consistently across dev/staging/prod.
    __table_args__ = (
        Index("ix_products_category", "category"),
        Index("ix_products_brand", "brand"),
        Index("ix_products_status", "status"),
        # A composite index on (deleted_at, id) would be added here in a
        # high-traffic production system, since almost every query filters
        # `WHERE deleted_at IS NULL` — see the "how this scales" note below.
    )

    # --- Primary key -----------------------------------------------------
    # `Mapped[int]` (not `Mapped[int | None]`) tells SQLAlchemy this column
    # is NOT NULL. `autoincrement=True` is the default for a single-column
    # integer primary key, but we spell it out for clarity/teaching purposes.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # --- Core fields -------------------------------------------------------
    # String(255): MySQL requires a length for VARCHAR. 255 is a conventional
    # ceiling for a "name"-type field — long enough for any real product name,
    # short enough to keep the index compact.
    name: Mapped[str] = mapped_column(String(255), nullable=False)

    # Text (not String) because product descriptions can be long-form and
    # have no natural fixed maximum length; MySQL stores TEXT columns
    # off-row, which is appropriate for content we rarely filter/sort by
    # directly (we only ever search it with LIKE, never index it for exact
    # matches).
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # unique=True creates a UNIQUE INDEX at the database level. This is
    # deliberate belt-and-braces: the service layer will *also* check SKU
    # uniqueness before insert (so we can raise a clean, friendly
    # `DuplicateSKUException` instead of surfacing a raw DB error), but the
    # database-level constraint is the real guarantee — it protects against
    # race conditions where two requests check "is this SKU free?"
    # simultaneously and both see "yes" before either has inserted.
    sku: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)

    category: Mapped[str] = mapped_column(String(100), nullable=False)
    brand: Mapped[str] = mapped_column(String(100), nullable=False)

    # Numeric(10, 2), NOT Float, for money.
    # Float is IEEE-754 binary floating point — it cannot represent many
    # decimal fractions exactly (0.1 + 0.2 != 0.3 in binary float math).
    # For currency, that's not a rounding curiosity, it's a correctness bug:
    # totals can drift by cents over many operations. Numeric(10, 2) is a
    # fixed-point decimal type (maps to MySQL's DECIMAL(10,2)): 10 total
    # digits, 2 after the decimal point — exact for currency up to
    # 99,999,999.99. Python represents this as `decimal.Decimal`, never `float`.
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)

    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # `Enum(ProductStatus)` maps our Python enum (app/core/constants.py) to a
    # MySQL ENUM column — the database itself now rejects any status value
    # outside {ACTIVE, INACTIVE, OUT_OF_STOCK, DISCONTINUED}, as a second
    # line of defense beneath Pydantic's validation at the API boundary.
    status: Mapped[ProductStatus] = mapped_column(
        Enum(ProductStatus),
        nullable=False,
        default=ProductStatus.ACTIVE,
        server_default=ProductStatus.ACTIVE.value,
    )

    # --- Soft delete ---------------------------------------------------------
    # Soft delete: instead of DELETEing a row (which destroys the record
    # permanently and breaks any foreign key referencing it, e.g. past
    # orders that reference this product), we set `deleted_at` to the
    # current timestamp. A NULL `deleted_at` means "still active"; a non-NULL
    # value means "soft-deleted at this time".
    #
    # Why not a boolean `is_deleted` flag instead: `deleted_at` gives you the
    # boolean for free (`deleted_at IS NULL`) *plus* an audit trail of *when*
    # it was deleted, which product/support/compliance teams frequently need
    # ("when was this discontinued?") without any extra column.
    deleted_at: Mapped[datetime | None] = mapped_column(MySQLDateTime(fsp=6), nullable=True, default=None)

    # The public URL of this product's image in the configured S3-compatible
    # bucket (Railway Bucket). NULL until an image is uploaded via
    # `POST /products/{id}/image`. We store only the URL, never the image
    # bytes themselves — the bucket is the source of truth for file content,
    # MySQL just points at it. String(500) comfortably fits any real bucket
    # URL (path-style or virtual-hosted-style), with headroom to spare.
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)

    def __repr__(self) -> str:
        """
        Developer-facing representation, shown in logs/debuggers/REPL.

        Deliberately NOT the same as the API response shape (that's the
        Pydantic schemas' job in Step 6) — this is for humans reading logs,
        so it's short and identifies the row, not a full field dump.
        """
        return f"<Product id={self.id} sku={self.sku!r} name={self.name!r}>"

    @property
    def is_deleted(self) -> bool:
        """Convenience accessor: True if this product has been soft-deleted."""
        return self.deleted_at is not None
