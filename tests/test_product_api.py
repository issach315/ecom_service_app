"""
Integration tests: drive the full Product API over HTTP (in-process, via
the `client` fixture from conftest.py), hitting real services, real
repositories, and a real MySQL test database end to end.

Why these tests exist, and how they differ from test_schemas.py
--------------------------------------------------------------------
test_schemas.py checks "is this input shaped correctly" in isolation.
These tests check "does the whole system behave correctly" — that a create
request really lands a row in MySQL, that a soft-deleted product really
disappears from every read path, that the discontinued-status business
rule really blocks the request at the HTTP layer, not just somewhere deep
in the service. This is what actually proves Steps 1-13 work together, not
just individually.
"""

from decimal import Decimal

from httpx import AsyncClient


def _create_payload(**overrides: object) -> dict:
    """Same 'valid defaults + overrides' helper pattern as test_schemas.py — see that file's version for the rationale."""
    base = {
        "name": "Integration Test Product",
        "description": "Created by the automated test suite",
        "sku": "INT-TEST-1",
        "category": "TestCategory",
        "brand": "TestBrand",
        "price": 49.99,
        "quantity": 10,
    }
    base.update(overrides)
    return base


class TestCreateProduct:
    async def test_create_product_returns_201_with_envelope(self, client: AsyncClient) -> None:
        response = await client.post("/api/v1/products", json=_create_payload())

        assert response.status_code == 201
        body = response.json()
        assert body["success"] is True
        assert body["message"] == "Product created successfully"
        assert body["data"]["sku"] == "INT-TEST-1"
        assert body["data"]["id"] is not None
        # Soft-delete's `deleted_at` is deliberately excluded from the
        # public response shape (see ProductResponse's docstring) — this
        # test pins that contract down.
        assert "deleted_at" not in body["data"]

    async def test_duplicate_sku_returns_409(self, client: AsyncClient) -> None:
        await client.post("/api/v1/products", json=_create_payload(sku="DUP-SKU"))
        response = await client.post("/api/v1/products", json=_create_payload(sku="DUP-SKU", name="Different Name"))

        assert response.status_code == 409
        body = response.json()
        assert body["success"] is False
        assert body["error_code"] == "DUPLICATE_SKU"

    async def test_invalid_price_returns_422_with_field_details(self, client: AsyncClient) -> None:
        response = await client.post("/api/v1/products", json=_create_payload(price=0))

        assert response.status_code == 422
        body = response.json()
        assert body["error_code"] == "VALIDATION_ERROR"
        # `details` carries the field-level Pydantic errors (see
        # exceptions/error_response.py's `details` field) — assert the
        # failing field is actually identifiable, not just "something failed".
        assert any("price" in error["loc"] for error in body["details"])


class TestGetProduct:
    async def test_get_existing_product_returns_200(self, client: AsyncClient) -> None:
        created = (await client.post("/api/v1/products", json=_create_payload(sku="GET-1"))).json()["data"]

        response = await client.get(f"/api/v1/products/{created['id']}")

        assert response.status_code == 200
        assert response.json()["data"]["sku"] == "GET-1"

    async def test_get_nonexistent_product_returns_404(self, client: AsyncClient) -> None:
        response = await client.get("/api/v1/products/999999")

        assert response.status_code == 404
        body = response.json()
        assert body["error_code"] == "PRODUCT_NOT_FOUND"
        assert body["path"] == "/api/v1/products/999999"


class TestListFilterSearchSortPaginate:
    async def _seed(self, client: AsyncClient) -> None:
        """Create a known set of products covering multiple categories/brands/prices for the tests below."""
        products = [
            {"name": "iPhone 15", "sku": "P-IPH", "category": "Mobile", "brand": "Apple", "price": 999.99, "description": "Apple smartphone"},
            {"name": "Galaxy S24", "sku": "P-GAL", "category": "Mobile", "brand": "Samsung", "price": 799.99, "description": "Samsung smartphone"},
            {"name": "MacBook Pro", "sku": "P-MBP", "category": "Laptop", "brand": "Apple", "price": 1999.99, "description": "Apple laptop"},
            {"name": "ThinkPad X1", "sku": "P-TPX", "category": "Laptop", "brand": "Lenovo", "price": 1499.99, "description": "Business laptop"},
        ]
        for product in products:
            response = await client.post("/api/v1/products", json=_create_payload(**product))
            assert response.status_code == 201

    async def test_list_returns_paginated_envelope_shape(self, client: AsyncClient) -> None:
        await self._seed(client)

        response = await client.get("/api/v1/products")

        assert response.status_code == 200
        data = response.json()["data"]
        for key in ("items", "page", "page_size", "total_records", "total_pages", "has_next", "has_previous"):
            assert key in data
        assert data["total_records"] == 4

    async def test_filter_by_category_and_brand(self, client: AsyncClient) -> None:
        await self._seed(client)

        response = await client.get("/api/v1/products", params={"category": "Mobile", "brand": "Apple"})

        data = response.json()["data"]
        assert data["total_records"] == 1
        assert data["items"][0]["sku"] == "P-IPH"

    async def test_price_range_filter(self, client: AsyncClient) -> None:
        await self._seed(client)

        response = await client.get("/api/v1/products", params={"price_min": "700", "price_max": "1000"})

        skus = {item["sku"] for item in response.json()["data"]["items"]}
        assert skus == {"P-IPH", "P-GAL"}

    async def test_keyword_search_matches_description(self, client: AsyncClient) -> None:
        await self._seed(client)

        response = await client.get("/api/v1/products", params={"keyword": "laptop"})

        skus = {item["sku"] for item in response.json()["data"]["items"]}
        assert skus == {"P-MBP", "P-TPX"}

    async def test_sort_by_price_descending(self, client: AsyncClient) -> None:
        await self._seed(client)

        response = await client.get("/api/v1/products", params={"sort_by": "price", "order": "desc"})

        prices = [Decimal(item["price"]) for item in response.json()["data"]["items"]]
        assert prices == sorted(prices, reverse=True)

    async def test_pagination_second_page_has_previous_and_correct_items(self, client: AsyncClient) -> None:
        await self._seed(client)

        first_page = (await client.get("/api/v1/products", params={"page": 1, "page_size": 2, "sort_by": "name", "order": "asc"})).json()["data"]
        second_page = (await client.get("/api/v1/products", params={"page": 2, "page_size": 2, "sort_by": "name", "order": "asc"})).json()["data"]

        assert first_page["has_previous"] is False
        assert first_page["has_next"] is True
        assert second_page["has_previous"] is True
        assert second_page["total_pages"] == 2
        first_page_skus = {item["sku"] for item in first_page["items"]}
        second_page_skus = {item["sku"] for item in second_page["items"]}
        # No overlap between pages — every product appears exactly once
        # across the two pages, which is the fundamental correctness
        # property LIMIT/OFFSET pagination must uphold.
        assert first_page_skus.isdisjoint(second_page_skus)
        assert first_page_skus | second_page_skus == {"P-IPH", "P-GAL", "P-MBP", "P-TPX"}


class TestUpdateProduct:
    async def test_update_product_success(self, client: AsyncClient) -> None:
        created = (await client.post("/api/v1/products", json=_create_payload(sku="UPD-1"))).json()["data"]

        response = await client.put(
            f"/api/v1/products/{created['id']}",
            json=_create_payload(sku="UPD-1", price=59.99, quantity=3, status="ACTIVE"),
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["price"] == "59.99"
        assert data["quantity"] == 3

    async def test_update_nonexistent_product_returns_404(self, client: AsyncClient) -> None:
        # `status` is required on ProductUpdateRequest (unlike create, where
        # it defaults) — a well-formed body is needed here so this test
        # actually exercises the "product doesn't exist" path (404) rather
        # than tripping schema validation (422) first.
        response = await client.put(
            "/api/v1/products/999999",
            json=_create_payload(sku="DOESNT-MATTER", status="ACTIVE"),
        )
        assert response.status_code == 404

    async def test_update_to_duplicate_sku_returns_409(self, client: AsyncClient) -> None:
        first = (await client.post("/api/v1/products", json=_create_payload(sku="TAKEN-SKU"))).json()["data"]
        second = (await client.post("/api/v1/products", json=_create_payload(sku="OTHER-SKU"))).json()["data"]

        response = await client.put(
            f"/api/v1/products/{second['id']}",
            json=_create_payload(sku="TAKEN-SKU", status="ACTIVE"),
        )

        assert response.status_code == 409
        assert first["sku"] == "TAKEN-SKU"  # sanity: confirms which product legitimately owns the SKU

    async def test_discontinued_product_status_cannot_change(self, client: AsyncClient) -> None:
        """
        Business rule from ProductService.update_product: once DISCONTINUED,
        a product's status can never change again. See that method's
        docstring for the real-world justification.
        """
        created = (await client.post("/api/v1/products", json=_create_payload(sku="DISC-1"))).json()["data"]
        product_id = created["id"]

        discontinue_response = await client.put(
            f"/api/v1/products/{product_id}",
            json=_create_payload(sku="DISC-1", status="DISCONTINUED"),
        )
        assert discontinue_response.status_code == 200
        assert discontinue_response.json()["data"]["status"] == "DISCONTINUED"

        reactivate_response = await client.put(
            f"/api/v1/products/{product_id}",
            json=_create_payload(sku="DISC-1", status="ACTIVE"),
        )
        assert reactivate_response.status_code == 400
        body = reactivate_response.json()
        assert body["error_code"] == "BUSINESS_VALIDATION_ERROR"


class TestDeleteProduct:
    async def test_soft_delete_returns_204_and_excludes_from_future_reads(self, client: AsyncClient) -> None:
        created = (await client.post("/api/v1/products", json=_create_payload(sku="DEL-1"))).json()["data"]
        product_id = created["id"]

        delete_response = await client.delete(f"/api/v1/products/{product_id}")
        assert delete_response.status_code == 204
        assert delete_response.content == b""  # 204 must carry no response body

        get_response = await client.get(f"/api/v1/products/{product_id}")
        assert get_response.status_code == 404

        list_response = await client.get("/api/v1/products")
        skus_in_list = {item["sku"] for item in list_response.json()["data"]["items"]}
        assert "DEL-1" not in skus_in_list

    async def test_deleting_already_deleted_product_returns_404_not_success(self, client: AsyncClient) -> None:
        """
        A repeat delete must NOT silently report success — that would hide
        the fact that the client is operating on a resource that's already
        gone, which is worth surfacing as a 404, not swallowing.
        """
        created = (await client.post("/api/v1/products", json=_create_payload(sku="DEL-2"))).json()["data"]
        product_id = created["id"]

        await client.delete(f"/api/v1/products/{product_id}")
        second_delete = await client.delete(f"/api/v1/products/{product_id}")

        assert second_delete.status_code == 404


class TestUploadProductImage:
    """
    Exercises `POST /products/{id}/image` against the `FakeImageStorage`
    double (see conftest.py's `image_storage` fixture) — no real bucket
    involved, but the full route -> service -> ImageStorage-interface
    contract is still exercised end to end.
    """

    async def test_upload_image_returns_200_with_url(self, client: AsyncClient, image_storage) -> None:
        created = (await client.post("/api/v1/products", json=_create_payload(sku="IMG-1"))).json()["data"]
        assert created["image_url"] is None

        response = await client.post(
            f"/api/v1/products/{created['id']}/image",
            files={"file": ("photo.jpg", b"fake-jpeg-bytes", "image/jpeg")},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["message"] == "Product image uploaded successfully"
        assert body["data"]["image_url"] is not None
        # The uploaded bytes really reached the storage layer, under a key
        # namespaced by this product's ID (see ProductService.upload_product_image).
        (key, content), = image_storage.uploaded.items()
        assert key.startswith(f"products/{created['id']}/")
        assert content == b"fake-jpeg-bytes"

    async def test_replacing_image_deletes_the_old_one(self, client: AsyncClient, image_storage) -> None:
        created = (await client.post("/api/v1/products", json=_create_payload(sku="IMG-2"))).json()["data"]

        first = await client.post(
            f"/api/v1/products/{created['id']}/image",
            files={"file": ("first.png", b"first-bytes", "image/png")},
        )
        first_url = first.json()["data"]["image_url"]

        second = await client.post(
            f"/api/v1/products/{created['id']}/image",
            files={"file": ("second.png", b"second-bytes", "image/png")},
        )

        assert second.status_code == 200
        assert second.json()["data"]["image_url"] != first_url
        assert first_url in image_storage.deleted_urls

    async def test_upload_unsupported_content_type_returns_400(self, client: AsyncClient) -> None:
        created = (await client.post("/api/v1/products", json=_create_payload(sku="IMG-3"))).json()["data"]

        response = await client.post(
            f"/api/v1/products/{created['id']}/image",
            files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "INVALID_IMAGE"

    async def test_upload_oversized_file_returns_400(self, client: AsyncClient) -> None:
        created = (await client.post("/api/v1/products", json=_create_payload(sku="IMG-4"))).json()["data"]
        oversized = b"0" * (5 * 1024 * 1024 + 1)  # one byte over MAX_IMAGE_SIZE_BYTES

        response = await client.post(
            f"/api/v1/products/{created['id']}/image",
            files={"file": ("big.jpg", oversized, "image/jpeg")},
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "INVALID_IMAGE"

    async def test_upload_to_nonexistent_product_returns_404(self, client: AsyncClient) -> None:
        response = await client.post(
            "/api/v1/products/999999/image",
            files={"file": ("photo.jpg", b"fake-jpeg-bytes", "image/jpeg")},
        )

        assert response.status_code == 404
        assert response.json()["error_code"] == "PRODUCT_NOT_FOUND"


class TestHealthCheck:
    async def test_health_check_returns_ok(self, client: AsyncClient) -> None:
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
