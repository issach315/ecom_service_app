"""
Unit tests for Pydantic request schemas — pure validation logic, no
database, no HTTP client, no async fixtures needed.

Why these tests exist, and why they're kept separate from the API tests
--------------------------------------------------------------------------
These tests run in milliseconds and need nothing but the `app.schemas`
module — no MySQL connection, no running app. They pin down the exact
validation contract from the spec: name required, price > 0, quantity >= 0,
brand/category required, and the price_min <= price_max cross-field rule.
Because they're this cheap to run, they're the tests you'd run on every
single keystroke in a tight development loop (`pytest tests/test_schemas.py -v`),
long before running the slower, database-backed integration suite.
"""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.core.constants import ProductStatus
from app.schemas.product_request import ProductCreateRequest, ProductFilterParams


def _valid_create_kwargs(**overrides: object) -> dict:
    """
    A helper that returns a complete, valid set of ProductCreateRequest
    kwargs, with any fields overridden by the caller. This is a common
    testing pattern: define "what a normal, valid request looks like" once,
    then each test only specifies the ONE field it's actually testing —
    keeping each test's intent obvious at a glance instead of repeating all
    seven fields in every single test function.
    """
    base = {
        "name": "Test Product",
        "description": "A product used in tests",
        "sku": "TEST-SKU-1",
        "category": "TestCategory",
        "brand": "TestBrand",
        "price": Decimal("19.99"),
        "quantity": 5,
        "status": ProductStatus.ACTIVE,
    }
    base.update(overrides)
    return base


def test_valid_product_create_request_succeeds() -> None:
    request = ProductCreateRequest(**_valid_create_kwargs())
    assert request.name == "Test Product"
    assert request.price == Decimal("19.99")


@pytest.mark.parametrize("bad_price", [Decimal("0"), Decimal("-10.00")])
def test_price_must_be_greater_than_zero(bad_price: Decimal) -> None:
    """Spec: 'Price > 0' — zero and negative prices must both be rejected."""
    with pytest.raises(ValidationError):
        ProductCreateRequest(**_valid_create_kwargs(price=bad_price))


def test_quantity_cannot_be_negative() -> None:
    """Spec: 'Quantity >= 0' — zero is valid (out of stock), negative is not."""
    with pytest.raises(ValidationError):
        ProductCreateRequest(**_valid_create_kwargs(quantity=-1))

    # Zero must NOT raise — it's the valid "out of stock" representation.
    request = ProductCreateRequest(**_valid_create_kwargs(quantity=0))
    assert request.quantity == 0


@pytest.mark.parametrize("field", ["name", "sku", "category", "brand"])
def test_required_text_fields_reject_blank_after_trim(field: str) -> None:
    """
    Spec: name/brand/category required, and SKU non-empty. Whitespace-only
    input ("   ") passes a naive `min_length=1` check but is not a
    meaningful value — this test pins down that our custom validator (see
    ProductCreateRequest.strip_and_reject_blank) actually catches that case.
    """
    with pytest.raises(ValidationError):
        ProductCreateRequest(**_valid_create_kwargs(**{field: "   "}))


def test_name_is_trimmed_of_surrounding_whitespace() -> None:
    request = ProductCreateRequest(**_valid_create_kwargs(name="  Padded Name  "))
    assert request.name == "Padded Name"


def test_missing_required_field_raises_validation_error() -> None:
    """Omitting a required field entirely (not just leaving it blank) must also fail."""
    incomplete = _valid_create_kwargs()
    del incomplete["sku"]
    with pytest.raises(ValidationError):
        ProductCreateRequest(**incomplete)


def test_filter_params_default_to_sane_pagination_and_sorting() -> None:
    filters = ProductFilterParams()
    assert filters.page == 1
    assert filters.page_size == 10
    assert filters.category is None
    assert filters.keyword is None


def test_filter_params_reject_price_min_greater_than_price_max() -> None:
    """Cross-field rule: price_min must not exceed price_max (ProductFilterParams.validate_price_range)."""
    with pytest.raises(ValidationError):
        ProductFilterParams(price_min=Decimal("100"), price_max=Decimal("50"))


def test_filter_params_allow_equal_price_min_and_max() -> None:
    """An equal min/max is a valid (if narrow) range — the boundary case of the price_min <= price_max rule."""
    filters = ProductFilterParams(price_min=Decimal("50"), price_max=Decimal("50"))
    assert filters.price_min == filters.price_max


def test_filter_params_reject_page_size_above_maximum() -> None:
    """Spec: page_size is capped (MAX_PAGE_SIZE = 100) to prevent unbounded result sets."""
    with pytest.raises(ValidationError):
        ProductFilterParams(page_size=1000)


def test_filter_params_reject_page_below_one() -> None:
    with pytest.raises(ValidationError):
        ProductFilterParams(page=0)
