"""
The Product API routes — the presentation layer.

Why this file exists
---------------------
This is the ONLY layer that knows about HTTP: status codes, request/response
JSON shapes, path/query parameters. Every route function here follows the
exact same shape: parse input (FastAPI + Pydantic does this automatically
via type hints) -> call exactly one service method -> wrap the result in
the standard envelope -> return. There is deliberately NO business logic
here (no SKU checks, no soft-delete logic) — if you find yourself writing
an `if` statement that makes a business decision inside a route function,
that logic belongs in ProductService instead.

Request flow through this file, end to end, for e.g. `GET /products/5`:

    Client
      |  HTTP GET /api/v1/products/5
      v
    Router (this file) — FastAPI matches the path, injects `product_id=5`
      |                   and a ready-to-use ProductService via Depends()
      v
    Service (product_service.py) — get_product(5): calls repository,
      |                             raises ProductNotFoundException if missing
      v
    Repository (product_repository.py) — get_by_id(5): builds a SELECT
      |                                   with deleted_at IS NULL, executes it
      v
    Database (MySQL) — returns the matching row (or none)
      |
      v
    Repository — returns a `Product` ORM instance (or None) back up
      |
      v
    Service — returns the `Product` instance (or raises 404) back up
      |
      v
    Router — converts `Product` -> `ProductResponse` (Pydantic), wraps it in
      |       `APIResponse`, returns it
      v
    Client <- JSON: {"success": true, "message": "...", "data": {...}}

If `get_product` raises `ProductNotFoundException` anywhere in that chain,
none of the remaining steps run — the exception propagates straight up
through the router to the global exception handler (exceptions/handlers.py),
which builds the 404 JSON response instead. The route function's own code
never needs a `try/except` for this — that's the entire point of the
global exception handler pattern from Step 7.
"""

from fastapi import APIRouter, Depends, File, Path, UploadFile, status

from app.api.dependencies import get_product_service
from app.schemas.common import APIResponse, PaginatedResponse
from app.schemas.product_request import ProductCreateRequest, ProductFilterParams, ProductUpdateRequest
from app.schemas.product_response import ProductResponse
from app.services.product_service import ProductService
from app.utils.responses import success_response

# `prefix="/products"`: every route below is relative to this, so
# `@router.post("")` actually serves `POST /products` once this router is
# mounted under `/api/v1` in main.py (Step 13). `tags=["Products"]` groups
# these routes together under one heading in the auto-generated OpenAPI
# docs (visible at /docs) — purely a documentation/organization aid, no
# effect on routing behavior.
router = APIRouter(prefix="/products", tags=["Products"])


@router.post(
    "",
    response_model=APIResponse[ProductResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create a new product",
)
async def create_product(
    payload: ProductCreateRequest,
    service: ProductService = Depends(get_product_service),
) -> APIResponse[ProductResponse]:
    """
    `POST /products`

    `payload: ProductCreateRequest` as a plain parameter (no `Depends`,
    no `Body(...)` needed): FastAPI recognizes a Pydantic model type-hinted
    parameter as "parse this from the JSON request body" automatically.
    If the body doesn't match `ProductCreateRequest`'s shape/constraints,
    FastAPI raises `RequestValidationError` BEFORE this function body ever
    runs — the 422 response is built by our validation_exception_handler
    (Step 7), not by any code here.
    """
    product = await service.create_product(payload)
    # `ProductResponse.model_validate(product)`: converts the SQLAlchemy
    # ORM instance into our response schema, using `from_attributes=True`
    # (configured on ProductResponse) to read attributes off the ORM object
    # rather than expecting a dict.
    return success_response(
        data=ProductResponse.model_validate(product),
        message="Product created successfully",
    )


@router.get(
    "",
    response_model=APIResponse[PaginatedResponse[ProductResponse]],
    status_code=status.HTTP_200_OK,
    summary="List, search, filter, and sort products (paginated)",
)
async def list_products(
    filters: ProductFilterParams = Depends(),
    service: ProductService = Depends(get_product_service),
) -> APIResponse[PaginatedResponse[ProductResponse]]:
    """
    `GET /products?category=Mobile&brand=Apple&price_min=100&price_max=999&keyword=phone&sort_by=price&order=asc&page=1&page_size=10`

    `filters: ProductFilterParams = Depends()`: this is the FastAPI pattern
    for "bind a whole Pydantic model from query parameters" — every field
    on `ProductFilterParams` (category, brand, status, price_min, price_max,
    keyword, page, page_size, sort_by, order) becomes its own documented
    query parameter in OpenAPI, each independently validated by Pydantic
    (including the cross-field price_min <= price_max check) before this
    function runs. One endpoint transparently handles plain listing (no
    query params), filtering, searching, and sorting — they're all just
    optional fields on the same schema.
    """
    pagination_result = await service.list_products(filters)
    return success_response(
        data=PaginatedResponse[ProductResponse](
            items=[ProductResponse.model_validate(p) for p in pagination_result.items],
            page=pagination_result.page,
            page_size=pagination_result.page_size,
            total_records=pagination_result.total_records,
            total_pages=pagination_result.total_pages,
            has_next=pagination_result.has_next,
            has_previous=pagination_result.has_previous,
        ),
        message="Products retrieved successfully",
    )


@router.get(
    "/{product_id}",
    response_model=APIResponse[ProductResponse],
    status_code=status.HTTP_200_OK,
    summary="Get a single product by ID",
)
async def get_product(
    product_id: int = Path(..., ge=1, description="The product's numeric ID"),
    service: ProductService = Depends(get_product_service),
) -> APIResponse[ProductResponse]:
    """
    `GET /products/{id}`

    `Path(..., ge=1)`: rejects `product_id=0` or negative values with a 422
    before the service layer is ever called — an ID of 0 or -1 can never
    correspond to a real row (our primary key starts at 1), so there's no
    reason to spend a database round-trip finding that out.
    """
    product = await service.get_product(product_id)
    return success_response(data=ProductResponse.model_validate(product), message="Product retrieved successfully")


@router.put(
    "/{product_id}",
    response_model=APIResponse[ProductResponse],
    status_code=status.HTTP_200_OK,
    summary="Update (replace) an existing product",
)
async def update_product(
    payload: ProductUpdateRequest,
    product_id: int = Path(..., ge=1, description="The product's numeric ID"),
    service: ProductService = Depends(get_product_service),
) -> APIResponse[ProductResponse]:
    """
    `PUT /products/{id}`

    Note the ordering of parameters: `payload` (body) before `product_id`
    (path) is fine in Python/FastAPI — FastAPI determines each parameter's
    source (body vs path vs query vs dependency) from its type/default, not
    from declaration order, so this reads naturally without needing to
    match the exact order of variables elsewhere.
    """
    product = await service.update_product(product_id, payload)
    return success_response(data=ProductResponse.model_validate(product), message="Product updated successfully")


@router.post(
    "/{product_id}/image",
    response_model=APIResponse[ProductResponse],
    status_code=status.HTTP_200_OK,
    summary="Upload (or replace) a product's image",
)
async def upload_product_image(
    product_id: int = Path(..., ge=1, description="The product's numeric ID"),
    file: UploadFile = File(..., description="Image file (jpeg/png/webp, max 5 MB)"),
    service: ProductService = Depends(get_product_service),
) -> APIResponse[ProductResponse]:
    """
    `POST /products/{id}/image` — `multipart/form-data` with a single `file` field.

    Deliberately a separate endpoint from `PUT /products/{id}`, not a field
    bundled into that JSON body: `PUT`'s payload is (and stays) a clean,
    fully-typed `ProductUpdateRequest` — mixing binary file upload into that
    would force it into `multipart/form-data` too, losing FastAPI's
    automatic JSON schema validation for every other field. A dedicated
    sub-resource route is the conventional REST shape for "upload a file
    attached to resource X" (see e.g. GitHub's own API for repo/user avatars).

    `file.read()` loads the whole upload into memory before validating
    size — acceptable here because `MAX_IMAGE_SIZE_BYTES` (5 MB) bounds how
    much memory a single request can ever consume; a much larger limit
    would call for streaming validation instead.
    """
    content = await file.read()
    product = await service.upload_product_image(
        product_id=product_id,
        content=content,
        content_type=file.content_type,
    )
    return success_response(data=ProductResponse.model_validate(product), message="Product image uploaded successfully")


@router.delete(
    "/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a product",
)
async def delete_product(
    product_id: int = Path(..., ge=1, description="The product's numeric ID"),
    service: ProductService = Depends(get_product_service),
) -> None:
    """
    `DELETE /products/{id}`

    Deliberately has NO `response_model` and returns `None`: per HTTP
    semantics, a `204 No Content` response must not include a response
    body at all. If we returned `success_response(...)` here the way every
    other route does, FastAPI would serialize a JSON body alongside a 204
    status — technically against the HTTP spec, and some HTTP clients
    handle a "204 with a body" inconsistently. Returning `None` with no
    `response_model` tells FastAPI/Starlette to send no body, which is the
    strictly correct behavior for this status code.
    """
    await service.delete_product(product_id)
