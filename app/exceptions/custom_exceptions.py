"""
Custom, business-meaningful exceptions raised by the service layer.

Why this file exists
---------------------
Python's built-in exceptions (`ValueError`, `KeyError`, ...) describe
*programming* problems, not *business* problems — catching a bare
`ValueError` at the API boundary can't tell you whether it means "product
not found" or "someone divided by zero in unrelated code". By defining our
own exception hierarchy, the service layer can raise
`raise ProductNotFoundException(product_id)` and mean exactly one thing,
which the global exception handler (handlers.py) can map to exactly one
HTTP status code and error code — no string-matching on error messages,
no guessing.

Why exceptions at all, instead of returning `None`/error tuples from the
service layer: exceptions let the "happy path" code in services/routes stay
linear and readable (no `if result is None: ...` after every single call),
while still guaranteeing an error can't be silently ignored — an
unhandled exception is loud, a swallowed `None` is silent and easy to miss.
"""


class AppException(Exception):
    """
    Base class for every custom exception in this application.

    Why a common base class: the global exception handler (handlers.py)
    registers ONE handler for `AppException`, not one handler per subclass.
    FastAPI's exception handling walks the exception's MRO (method
    resolution order) to find a matching handler, so registering a handler
    for this base class automatically covers every subclass below —
    adding a new exception type later (e.g. `InsufficientStockException`)
    requires zero changes to handlers.py.
    """

    #: Default HTTP status code for this exception type. Subclasses override.
    status_code: int = 500
    #: Machine-readable error code returned in the response body, meant for
    #: API clients to branch on programmatically (unlike `message`, which is
    #: human-readable and might change wording without notice).
    error_code: str = "INTERNAL_SERVER_ERROR"

    def __init__(self, message: str) -> None:
        self.message = message
        # Also pass to the base Exception so str(exc) and default logging
        # both show something useful even outside our custom handler.
        super().__init__(message)


class ProductNotFoundException(AppException):
    """
    Raised when a product lookup by ID finds no matching (non-deleted) row.

    404 Not Found is the correct status: the client asked for a specific
    resource by identifier, and it doesn't exist (or has been soft-deleted,
    which we deliberately treat identically to "doesn't exist" from the
    client's point of view — see repositories/product_repository.py).
    """

    status_code = 404
    error_code = "PRODUCT_NOT_FOUND"

    def __init__(self, product_id: int) -> None:
        super().__init__(f"Product with id {product_id} was not found")


class DuplicateSKUException(AppException):
    """
    Raised when creating/updating a product with a SKU that's already in use
    by a different product.

    409 Conflict is the correct status: the request is well-formed (a 400
    would be wrong — there's nothing syntactically invalid about the SKU
    string itself), but it conflicts with the current state of the server's
    data (another resource already owns this SKU).
    """

    status_code = 409
    error_code = "DUPLICATE_SKU"

    def __init__(self, sku: str) -> None:
        super().__init__(f"A product with SKU '{sku}' already exists")


class InvalidImageException(AppException):
    """
    Raised when an uploaded product image fails validation: an unsupported
    content type, or a file larger than `MAX_IMAGE_SIZE_BYTES`.

    400 Bad Request: like `BusinessValidationException`, this is a rule
    Pydantic can't express (the upload endpoint receives raw multipart
    bytes, not a JSON body it could validate declaratively), but it's still
    "the request itself is malformed", not a conflict with server state.
    """

    status_code = 400
    error_code = "INVALID_IMAGE"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class ImageStorageUnavailableException(AppException):
    """
    Raised when the image upload endpoint is called but no bucket is
    configured (`S3_ENABLED=false`, the default — see core/config.py).

    503 Service Unavailable: the request itself is fine, but a required
    downstream dependency isn't configured/reachable in this environment —
    distinct from a 500, which would imply an application bug.
    """

    status_code = 503
    error_code = "IMAGE_STORAGE_UNAVAILABLE"

    def __init__(self) -> None:
        super().__init__("Image storage is not configured on this server")


class BusinessValidationException(AppException):
    """
    Raised for business-rule violations that Pydantic's schema-level
    validation cannot express, because they require information Pydantic
    doesn't have access to (e.g. a rule that depends on current database
    state, or a rule that only applies to certain combinations of an
    existing record's fields).

    400 Bad Request: distinct from Pydantic's 422 (schema/shape validation,
    handled automatically by FastAPI before your code even runs) — this is
    for rules the *service layer* enforces after the request is already
    shape-valid.
    """

    status_code = 400
    error_code = "BUSINESS_VALIDATION_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
