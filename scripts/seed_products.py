"""
Bulk-seed the `products` table with randomly generated products.

Why this exists
----------------
Pagination/filtering/sorting are hard to sanity-check with a handful of rows
(everything fits on one page). This script inserts a large, realistic-looking
batch of products directly via SQLAlchemy Core `insert()` in chunks, which is
far faster than creating one `Product()` ORM object per row and adding them
individually to a session.

Usage
-----
    uv run python -m scripts.seed_products                # inserts 10,000 products
    uv run python -m scripts.seed_products --count 500     # custom count
    uv run python -m scripts.seed_products --batch-size 2000

Must be run as a module (`-m scripts.seed_products`, not `scripts/seed_products.py`
directly) so the `app` package on the project root is importable.
"""

import argparse
import asyncio
import random
import uuid
from decimal import Decimal

from sqlalchemy import insert

from app.core.constants import ProductStatus
from app.core.database import AsyncSessionLocal, engine
from app.models.product import Product

# --- Reference data used to generate plausible-looking products -----------

CATEGORIES: dict[str, tuple[str, ...]] = {
    "Mobile": ("Apple", "Samsung", "OnePlus", "Xiaomi", "Google"),
    "Laptops": ("Apple", "Dell", "HP", "Lenovo", "Asus"),
    "Audio": ("Sony", "Bose", "JBL", "Sennheiser", "Apple"),
    "Wearables": ("Apple", "Samsung", "Garmin", "Fitbit", "Xiaomi"),
    "Cameras": ("Canon", "Nikon", "Sony", "Fujifilm", "Panasonic"),
    "Gaming": ("Sony", "Microsoft", "Nintendo", "Razer", "Logitech"),
    "Home Appliances": ("Philips", "LG", "Samsung", "Whirlpool", "Bosch"),
    "Footwear": ("Nike", "Adidas", "Puma", "Reebok", "New Balance"),
    "Apparel": ("Nike", "Adidas", "Levi's", "Zara", "H&M"),
    "Accessories": ("Anker", "Belkin", "Logitech", "Samsung", "Apple"),
}

ADJECTIVES = ("Pro", "Max", "Lite", "Plus", "Ultra", "Mini", "Air", "Neo", "Prime", "Edge")

PRICE_RANGES: dict[str, tuple[float, float]] = {
    "Mobile": (199.99, 1499.99),
    "Laptops": (399.99, 2999.99),
    "Audio": (19.99, 499.99),
    "Wearables": (49.99, 899.99),
    "Cameras": (149.99, 3499.99),
    "Gaming": (29.99, 599.99),
    "Home Appliances": (39.99, 1999.99),
    "Footwear": (24.99, 249.99),
    "Apparel": (9.99, 149.99),
    "Accessories": (4.99, 99.99),
}

# Roughly reflects a real catalog: mostly active, a minority in other states.
STATUS_WEIGHTS: dict[ProductStatus, float] = {
    ProductStatus.ACTIVE: 0.70,
    ProductStatus.OUT_OF_STOCK: 0.15,
    ProductStatus.INACTIVE: 0.10,
    ProductStatus.DISCONTINUED: 0.05,
}


def _random_price(category: str) -> Decimal:
    low, high = PRICE_RANGES[category]
    return Decimal(str(round(random.uniform(low, high), 2)))


def _random_status() -> ProductStatus:
    return random.choices(
        population=list(STATUS_WEIGHTS.keys()),
        weights=list(STATUS_WEIGHTS.values()),
        k=1,
    )[0]


def _build_product_row(index: int) -> dict:
    category = random.choice(list(CATEGORIES.keys()))
    brand = random.choice(CATEGORIES[category])
    adjective = random.choice(ADJECTIVES)
    model_number = random.randint(100, 999)
    name = f"{brand} {category} {adjective} {model_number}"

    status = _random_status()
    # A discontinued/out-of-stock product realistically has 0 stock on hand.
    quantity = 0 if status in (ProductStatus.DISCONTINUED, ProductStatus.OUT_OF_STOCK) else random.randint(1, 500)

    return {
        "name": name,
        "description": f"{brand} {category.lower()} — {adjective.lower()} edition, model {model_number}.",
        # uuid4 keeps this unique across repeated runs of this script, not
        # just within a single run, without needing to query existing SKUs.
        "sku": f"SKU-{uuid.uuid4().hex[:10].upper()}",
        "category": category,
        "brand": brand,
        "price": _random_price(category),
        "quantity": quantity,
        "status": status,
    }


async def seed(count: int, batch_size: int) -> None:
    inserted = 0
    async with AsyncSessionLocal() as session:
        while inserted < count:
            chunk_size = min(batch_size, count - inserted)
            rows = [_build_product_row(inserted + i) for i in range(chunk_size)]
            await session.execute(insert(Product), rows)
            await session.commit()
            inserted += chunk_size
            print(f"Inserted {inserted}/{count} products")

    await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the products table with random data.")
    parser.add_argument("--count", type=int, default=10_000, help="Number of products to insert (default: 10000)")
    parser.add_argument("--batch-size", type=int, default=1_000, help="Rows per INSERT batch (default: 1000)")
    args = parser.parse_args()

    if args.count <= 0:
        raise SystemExit("--count must be a positive integer")
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be a positive integer")

    asyncio.run(seed(args.count, args.batch_size))


if __name__ == "__main__":
    main()
