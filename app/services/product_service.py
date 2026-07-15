"""
The business logic layer for products: orchestrates repository calls,
enforces rules that need database state, and owns transaction boundaries.

Why this file exists
---------------------
Compare this to what a route handler would look like if it called the
repository directly: it would need to duplicate the "is this SKU already
taken" check in every place a product can be created or updated, decide for
itself when to commit, and directly raise HTTP-flavored errors — mixing
business rules with HTTP concerns. Centralizing that here means:

  - The rule "SKU must be unique" is enforced in exactly ONE place, no
    matter how many routes (today: create, update) end up needing it.
  - Routes stay thin: parse request -> call one service method -> shape
    response. All the "what actually happens" logic lives here, where it's
    unit-testable without spinning up FastAPI or an HTTP client at all
    (you can instantiate `ProductService` with a fake repository in a test).
  - This class raises `AppException` subclasses (ProductNotFoundException,
    etc.), never `HTTPException` — it has no concept of HTTP. The API layer
    (Step 12) is where these get translated to HTTP responses, via the
    global exception handlers from Step 7.
"""

from app.core.constants import ProductStatus
from app.exceptions.custom_exceptions import (
    BusinessValidationException,
    DuplicateSKUException,
    ProductNotFoundException,
)
from app.models.product import Product
from app.repositories.product_repository import ProductRepository
from app.schemas.product_request import ProductCreateRequest, ProductFilterParams, ProductUpdateRequest
from app.utils.pagination import PaginationResult


class ProductService:
    """
    Business operations for the Product entity.

    The service depends on `ProductRepository` (injected via the
    constructor — see api/dependencies.py for how FastAPI wires this up),
    not on a raw `AsyncSession`. This is deliberate: if the service needed
    the session directly, SQLAlchemy specifics would leak into business
    logic. Everything the service needs to do to the database is expressed
    through the repository's higher-level, intention-revealing method names
    (`get_by_sku`, `list_products`) instead.
    """

    def __init__(self, repository: ProductRepository) -> None:
        self.repository = repository

    async def create_product(self, payload: ProductCreateRequest) -> Product:
        """
        Create a new product.

        Request flow through this method:
          1. Business validation: is this SKU already in use? (a rule that
             needs a database lookup, so it can't live in the Pydantic
             schema, which only ever sees the incoming payload in isolation)
          2. Build a `Product` ORM instance from the validated request data.
          3. Hand it to the repository to INSERT + flush (assigns `id`).
          4. Commit — this is the actual transaction boundary: everything
             from step 2 onward either fully succeeds together or, if
             anything raises, none of it is persisted (the `get_db`
             dependency in core/database.py rolls back on any unhandled
             exception).
          5. Refresh, to pull back server-generated values (`created_at`,
             `updated_at`, MySQL's default `status` if not explicitly set)
             so the object we return reflects exactly what's now in the DB.
        """
        existing = await self.repository.get_by_sku(payload.sku)
        if existing is not None:
            raise DuplicateSKUException(payload.sku)

        product = Product(
            name=payload.name,
            description=payload.description,
            sku=payload.sku,
            category=payload.category,
            brand=payload.brand,
            price=payload.price,
            quantity=payload.quantity,
            status=payload.status,
        )
        product = await self.repository.create(product)
        await self.repository.commit()
        await self.repository.refresh(product)
        return product

    async def get_product(self, product_id: int) -> Product:
        """
        Fetch a single active product by ID, or raise `ProductNotFoundException`.

        Centralizing the "not found -> raise" translation here (rather than
        letting every caller check `if product is None` for itself) means
        every route that needs a product by ID — get-by-id, update, delete —
        gets identical 404 behavior for free by simply calling this method.
        """
        product = await self.repository.get_by_id(product_id)
        if product is None:
            raise ProductNotFoundException(product_id)
        return product

    async def list_products(self, filters: ProductFilterParams) -> PaginationResult[Product]:
        """
        List/search/filter/sort/paginate products.

        This method is almost a pure pass-through to the repository —
        that's fine and expected. Not every service method needs business
        logic; this one exists so routes never call the repository
        directly (keeping the layering rule "routes only talk to services"
        absolute, with no exceptions that would make the architecture
        harder to reason about later).
        """
        return await self.repository.list_products(filters)

    async def update_product(self, product_id: int, payload: ProductUpdateRequest) -> Product:
        """
        Replace an existing product's fields (PUT semantics — see
        ProductUpdateRequest's docstring).

        Two business rules enforced here that Pydantic cannot express,
        because both require knowing the CURRENT state of the row in the
        database, not just the shape of the incoming request:

          1. SKU uniqueness, excluding the product being updated itself
             (see ProductRepository.get_by_sku's `exclude_product_id`).
          2. Once a product's status is DISCONTINUED, it cannot be changed
             back to any other status — a common real-world inventory rule
             (a discontinued SKU is retired permanently; reintroducing the
             same product means creating a new SKU, not reviving the old
             one). This is a `BusinessValidationException` example: it's
             not a "does this look like valid input" question (that's
             Pydantic's job), it's a "is this transition allowed given what
             we already know about this specific row" question.
        """
        product = await self.get_product(product_id)  # raises ProductNotFoundException if missing

        if product.status == ProductStatus.DISCONTINUED and payload.status != ProductStatus.DISCONTINUED:
            raise BusinessValidationException(
                "Cannot change the status of a discontinued product. Create a new product instead."
            )

        if payload.sku != product.sku:
            duplicate = await self.repository.get_by_sku(payload.sku, exclude_product_id=product_id)
            if duplicate is not None:
                raise DuplicateSKUException(payload.sku)

        # Because `product` was loaded through this same repository's
        # session, SQLAlchemy is already tracking it. Mutating its
        # attributes directly and then flushing (inside repository.update)
        # is all that's needed — no manual "build an UPDATE statement" step.
        product.name = payload.name
        product.description = payload.description
        product.sku = payload.sku
        product.category = payload.category
        product.brand = payload.brand
        product.price = payload.price
        product.quantity = payload.quantity
        product.status = payload.status

        product = await self.repository.update(product)
        await self.repository.commit()
        await self.repository.refresh(product)
        return product

    async def delete_product(self, product_id: int) -> None:
        """
        Soft-delete a product.

        Returns nothing (the route layer maps this to `204 No Content`,
        which by HTTP convention carries no response body) — but note it
        still goes through `get_product` first, so deleting a non-existent
        (or already-deleted) product ID correctly raises
        `ProductNotFoundException` (404) rather than silently "succeeding"
        on nothing.
        """
        product = await self.get_product(product_id)
        await self.repository.soft_delete(product)
        await self.repository.commit()
