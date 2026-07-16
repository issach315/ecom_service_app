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

from uuid import uuid4

from app.core.constants import ALLOWED_IMAGE_CONTENT_TYPES, MAX_IMAGE_SIZE_BYTES, ProductStatus
from app.exceptions.custom_exceptions import (
    BusinessValidationException,
    DuplicateSKUException,
    ImageStorageUnavailableException,
    InvalidImageException,
    ProductNotFoundException,
)
from app.models.product import Product
from app.repositories.image_storage import ImageStorage
from app.repositories.product_cache import ProductCache
from app.repositories.product_repository import ProductRepository
from app.schemas.product_request import ProductCreateRequest, ProductFilterParams, ProductUpdateRequest
from app.schemas.product_response import ProductResponse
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

    def __init__(
        self,
        repository: ProductRepository,
        cache: ProductCache | None = None,
        image_storage: ImageStorage | None = None,
    ) -> None:
        self.repository = repository
        # `cache` is optional (None when CACHE_ENABLED=false, or in tests —
        # see api/dependencies.get_product_cache): every cache-aware method
        # below guards on `self.cache is not None` and falls through to
        # `self.repository` unchanged when it's absent, so this class works
        # identically with or without Redis.
        self.cache = cache
        # `image_storage` is optional the same way (None when S3_ENABLED=false,
        # or in tests — see api/dependencies.get_image_storage). Unlike the
        # cache, there's no fallback behavior for it: `upload_product_image`
        # raises `ImageStorageUnavailableException` when it's absent, since
        # there's no meaningful way to "degrade" an upload request.
        self.image_storage = image_storage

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

        # A brand-new product can appear in any number of cached list/search
        # pages (e.g. "all products in category X"), so every cached page
        # needs to be treated as stale — see product_cache.py for why this
        # is an O(1) version bump rather than hunting down affected keys.
        if self.cache is not None:
            await self.cache.bump_list_version()

        return product

    async def get_product(self, product_id: int) -> Product:
        """
        Fetch a single active product by ID for READ purposes (cache-aside),
        or raise `ProductNotFoundException`.

        Checks the cache first; on a hit, returns a *transient* `Product`
        built from the cached JSON — it is NOT attached to the current
        SQLAlchemy session, so it must never be mutated or handed to
        `repository.update()`/`repository.soft_delete()`. That's fine here
        because this method's only two callers are the `GET /products/{id}`
        route (read-only serialization) and `list_products` is separate —
        `update_product`/`delete_product` deliberately use
        `_get_tracked_product` instead, which always hits the database.

        On a miss, falls through to `_get_tracked_product` and populates
        the cache for next time before returning.
        """
        if self.cache is not None:
            cached = await self.cache.get_product(product_id)
            if cached is not None:
                return Product(**cached)

        product = await self._get_tracked_product(product_id)

        if self.cache is not None:
            await self.cache.set_product(product_id, ProductResponse.model_validate(product).model_dump(mode="json"))

        return product

    async def _get_tracked_product(self, product_id: int) -> Product:
        """
        Always hits the database; returns a live instance tracked by the
        CURRENT session. Used wherever the caller needs to mutate and
        persist the result — a cached, detached instance (as `get_product`
        may return) would silently fail to save any changes, since it was
        never `session.add()`-ed or loaded through this request's session.
        """
        product = await self.repository.get_by_id(product_id)
        if product is None:
            raise ProductNotFoundException(product_id)
        return product

    async def list_products(self, filters: ProductFilterParams) -> PaginationResult[Product]:
        """
        List/search/filter/sort/paginate products (cache-aside).

        Every distinct combination of filters/sort/page gets its own cache
        entry (see `ProductCache.build_list_key`) — a plain pass-through to
        the repository on a miss, same as before caching was added; the
        only difference is populating/consulting the cache around it.
        """
        cache_key: str | None = None
        if self.cache is not None:
            cache_key = await self.cache.build_list_key(filters)
            cached = await self.cache.get_list(cache_key)
            if cached is not None:
                return PaginationResult(
                    items=[Product(**item) for item in cached["items"]],
                    page=cached["page"],
                    page_size=cached["page_size"],
                    total_records=cached["total_records"],
                    total_pages=cached["total_pages"],
                    has_next=cached["has_next"],
                    has_previous=cached["has_previous"],
                )

        result = await self.repository.list_products(filters)

        if self.cache is not None:
            await self.cache.set_list(
                cache_key,
                {
                    "items": [ProductResponse.model_validate(p).model_dump(mode="json") for p in result.items],
                    "page": result.page,
                    "page_size": result.page_size,
                    "total_records": result.total_records,
                    "total_pages": result.total_pages,
                    "has_next": result.has_next,
                    "has_previous": result.has_previous,
                },
            )

        return result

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
        # `_get_tracked_product`, not `get_product`: this instance is about
        # to be mutated and flushed, so it must be the live, session-tracked
        # row from the database, never a cached/detached one.
        product = await self._get_tracked_product(product_id)  # raises ProductNotFoundException if missing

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

        # The cached copy of this product (if any) now describes the OLD
        # values, and the changed fields (category/brand/price/status, etc.)
        # may move it in or out of any number of cached list pages — drop
        # both rather than try to patch them in place (see product_cache.py).
        if self.cache is not None:
            await self.cache.invalidate_product(product_id)
            await self.cache.bump_list_version()

        return product

    async def upload_product_image(
        self,
        product_id: int,
        content: bytes,
        content_type: str | None,
    ) -> Product:
        """
        Upload a new image for an existing product, replacing any previous
        one.

        Validation order matters: we check the file itself (type, size)
        BEFORE touching the database or the bucket, so a bad upload never
        costs a wasted round-trip to either. Only after that do we confirm
        the product exists — cheapest, most certain rejections first.
        """
        if self.image_storage is None:
            raise ImageStorageUnavailableException()

        if content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
            raise InvalidImageException(
                f"Unsupported image type '{content_type}'. "
                f"Allowed types: {', '.join(sorted(ALLOWED_IMAGE_CONTENT_TYPES))}"
            )
        if len(content) > MAX_IMAGE_SIZE_BYTES:
            raise InvalidImageException(f"Image exceeds the maximum allowed size of {MAX_IMAGE_SIZE_BYTES // (1024 * 1024)} MB")

        # `_get_tracked_product`, not `get_product`: about to mutate and
        # flush, so this must be the live, session-tracked row — see
        # `update_product`'s docstring for why.
        product = await self._get_tracked_product(product_id)
        previous_image_url = product.image_url

        # A random key (not the client-supplied filename) avoids collisions
        # between two uploads for the same product and sidesteps any need
        # to sanitize an arbitrary client-provided string into a safe S3 key.
        extension = ALLOWED_IMAGE_CONTENT_TYPES[content_type]
        key = f"products/{product_id}/{uuid4().hex}{extension}"

        product.image_url = await self.image_storage.upload(key, content, content_type)
        product = await self.repository.update(product)
        await self.repository.commit()
        await self.repository.refresh(product)

        if self.cache is not None:
            await self.cache.invalidate_product(product_id)
            await self.cache.bump_list_version()

        # Clean up the old object only AFTER the new image is committed and
        # live — if this fails, the product already has a working image;
        # only an unused old object lingers in the bucket (see ImageStorage.delete_by_url).
        if previous_image_url is not None:
            await self.image_storage.delete_by_url(previous_image_url)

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
        product = await self._get_tracked_product(product_id)
        await self.repository.soft_delete(product)
        await self.repository.commit()

        if self.cache is not None:
            await self.cache.invalidate_product(product_id)
            await self.cache.bump_list_version()
