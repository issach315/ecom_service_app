# Product Management API

A production-style **Product Management REST API** for an e-commerce application, built as a hands-on learning project for FastAPI, SQLAlchemy 2.x (async), MySQL, and Alembic.

This project follows **layered architecture** (Presentation → Business → Persistence), the **Repository Pattern**, the **Service Layer Pattern**, and dependency injection throughout — the same patterns used in production FastAPI codebases at real companies.

---

## Table of Contents

- [Architecture](#architecture)
- [Folder Structure](#folder-structure)
- [Requirements](#requirements)
- [Installation](#installation)
- [Environment Variables](#environment-variables)
- [Run Locally](#run-locally)
- [Alembic / Migration Commands](#alembic--migration-commands)
- [How Pagination Works](#how-pagination-works)
- [Filtering Examples](#filtering-examples)
- [Sorting Examples](#sorting-examples)
- [Searching](#searching)
- [API Examples](#api-examples)
- [Error Responses](#error-responses)
- [Manually Triggering an Error (Testing the Dashboard)](#manually-triggering-an-error-testing-the-dashboard)
- [Running Tests](#running-tests)

---

## Architecture

```
Client
  |  HTTP request
  v
Presentation Layer   (app/api/)        <- parses HTTP, shapes responses, knows nothing about SQL
  |
  v
Business Layer       (app/services/)   <- business rules, orchestration, transaction boundaries
  |
  v
Persistence Layer    (app/repositories/) <- SQLAlchemy queries, knows nothing about HTTP
  |
  v
MySQL
```

Each layer only talks to the layer directly below it — a router never touches SQLAlchemy directly, and a repository never raises an `HTTPException`. This means:

- The service layer is testable without spinning up FastAPI or HTTP at all.
- Business rules (SKU uniqueness, the discontinued-status lock) live in exactly one place.
- Persistence details (MySQL, SQLAlchemy, LIMIT/OFFSET) can't leak into business logic.

Supporting cross-cutting concerns are layered in separately:

- **`app/exceptions/`** — custom domain exceptions + global exception handlers, so every error (business, validation, database, or unexpected) returns the same consistent JSON envelope.
- **`app/middleware/`** — request logging (method, path, status, duration, request ID) applied to every request automatically.
- **`app/utils/`** — reusable, framework-agnostic building blocks (pagination math, filter/sort query building, response envelope helpers) shared across repositories/routes.

---

## Folder Structure

```
ecom_app/
├── app/
│   ├── api/
│   │   ├── dependencies.py       # FastAPI DI providers (get_product_service, etc.)
│   │   └── v1/
│   │       └── products.py       # Product route handlers (presentation layer)
│   ├── core/
│   │   ├── config.py             # Pydantic Settings, loaded from .env
│   │   ├── database.py           # Async engine, session factory, get_db dependency
│   │   ├── security.py           # Reserved for future auth (not used — see file docstring)
│   │   └── constants.py          # Enums (ProductStatus, SortDirection...), pagination defaults
│   ├── models/
│   │   ├── base.py               # Declarative Base + TimestampMixin
│   │   └── product.py            # Product ORM model (maps to `products` table)
│   ├── schemas/
│   │   ├── product_request.py    # Create/Update/Filter request schemas (input validation)
│   │   ├── product_response.py   # Response schema (output shaping)
│   │   └── common.py             # APIResponse[T] envelope, PaginatedResponse[T]
│   ├── repositories/
│   │   ├── base_repository.py    # Generic CRUD building blocks
│   │   └── product_repository.py # Product-specific queries (soft-delete aware)
│   ├── services/
│   │   └── product_service.py    # Business rules + transaction boundaries
│   ├── exceptions/
│   │   ├── handlers.py           # Global exception handlers
│   │   ├── custom_exceptions.py  # ProductNotFoundException, DuplicateSKUException, ...
│   │   └── error_response.py     # Standard error JSON schema
│   ├── utils/
│   │   ├── pagination.py         # LIMIT/OFFSET pagination utility
│   │   ├── filters.py            # WHERE/ORDER BY query building
│   │   └── responses.py          # success_response() envelope helper
│   ├── middleware/
│   │   └── logging.py            # Request logging middleware
│   └── main.py                   # App factory: wires middleware, handlers, routers
├── migrations/                   # Alembic migration scripts (sibling of app/, not nested inside it)
├── tests/                        # pytest suite (unit + integration, real MySQL test DB)
├── alembic.ini
├── pyproject.toml                # Dependencies + tool config (uv-managed)
├── .env.example                  # Committed template — copy to .env and fill in real values
└── .env                          # Gitignored — your real local credentials
```

> **Note on folder layout vs. a common alternative:** `migrations/` and `tests/` live at the project root, as siblings of `app/`, rather than nested inside it. This is because Alembic's `env.py` needs a stable, simple way to import the application's models — nesting migrations three levels inside the package adds import-path fragility for no benefit. This is the layout most production FastAPI repositories use.

---

## Requirements

- **Python 3.13+**
- **MySQL 8.0+** running locally
- **[uv](https://docs.astral.sh/uv/)** — used for dependency management and virtual environments instead of pip/venv/poetry

---

## Installation

```bash
# 1. Clone/enter the project directory
cd ecom_app

# 2. Install dependencies (uv creates .venv automatically, pinned to Python 3.13)
uv sync

# 3. Copy the environment template and fill in your real MySQL credentials
cp .env.example .env        # macOS/Linux
Copy-Item .env.example .env # Windows PowerShell
```

`uv sync` reads `pyproject.toml` + `uv.lock` and installs the **exact** locked dependency versions into a project-local `.venv` — no manual `pip install`, no globally-installed packages.

---

## Environment Variables

Defined in `.env` (gitignored — never commit real credentials) and loaded via `app/core/config.py`. See `.env.example` for the full list with placeholder values. Key variables:

| Variable | Description | Example |
|---|---|---|
| `MYSQL_HOST` | MySQL server host | `localhost` |
| `MYSQL_PORT` | MySQL server port | `3306` |
| `MYSQL_USER` | MySQL username | `root` |
| `MYSQL_PASSWORD` | MySQL password | *(your real password)* |
| `MYSQL_DATABASE` | Database name | `ecommerce_db` |
| `DEBUG` | Enables verbose logging | `true` / `false` |
| `DB_ECHO_SQL` | Logs every SQL statement (see `core/database.py`) | `true` / `false` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | SQLAlchemy connection pool tuning | `5` / `10` |
| `CORS_ALLOWED_ORIGINS` | Comma-separated allowed origins | `http://localhost:3000,http://localhost:5173` |

---

## Run Locally

```bash
# 1. Make sure MySQL is running and the database from .env exists:
#    CREATE DATABASE ecommerce_db;

# 2. Apply migrations
uv run alembic upgrade head

# 3. Start the dev server (auto-reload on code changes)
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- Interactive API docs (Swagger UI): **http://127.0.0.1:8000/docs**
- Alternative docs (ReDoc): **http://127.0.0.1:8000/redoc**
- Health check: **http://127.0.0.1:8000/health**

---

## Alembic / Migration Commands

```bash
# Apply all pending migrations
uv run alembic upgrade head

# Generate a new migration by diffing models against the live database
uv run alembic revision --autogenerate -m "describe your change"

# Roll back the most recent migration
uv run alembic downgrade -1

# Show migration history
uv run alembic history

# Show the currently applied revision
uv run alembic current
```

**Important:** always review an autogenerated migration before applying it. Alembic's autogenerate is a heuristic diff — it cannot detect column *renames* (it sees them as drop+add, which would destroy data) and doesn't always pick up dialect-specific type parameter changes (this project hit exactly that case — see `migrations/versions/349ced76a50c_...py`, hand-written after autogenerate produced an empty migration for a MySQL-specific `DATETIME` precision change).

---

## How Pagination Works

Pagination is implemented with real SQL `LIMIT`/`OFFSET` (`app/utils/pagination.py`) — **never** Python list slicing. For `page=3, page_size=10`:

```sql
SELECT ... FROM products WHERE <filters> ORDER BY <sort> LIMIT 10 OFFSET 20;
```

`offset = (page - 1) * page_size` converts a 1-indexed API page number into a 0-indexed SQL offset. A second `COUNT(*)` query (reusing the exact same filter conditions) determines `total_records`, from which `total_pages`, `has_next`, and `has_previous` are computed.

Every list/search/filter response returns:

```json
{
  "success": true,
  "message": "Products retrieved successfully",
  "data": {
    "items": [ /* ... */ ],
    "page": 1,
    "page_size": 10,
    "total_records": 250,
    "total_pages": 25,
    "has_next": true,
    "has_previous": false
  }
}
```

`page_size` is capped at 100 (`MAX_PAGE_SIZE` in `app/core/constants.py`) to prevent a client from requesting an unbounded result set.

---

## Filtering Examples

All filters are optional query parameters on `GET /products` and can be combined freely:

```
GET /api/v1/products?category=Mobile
GET /api/v1/products?category=Mobile&brand=Apple
GET /api/v1/products?status=ACTIVE
GET /api/v1/products?price_min=100&price_max=999.99
GET /api/v1/products?category=Mobile&brand=Apple&price_min=500&price_max=1500
```

---

## Sorting Examples

```
GET /api/v1/products?sort_by=price&order=asc
GET /api/v1/products?sort_by=price&order=desc
GET /api/v1/products?sort_by=created_at&order=desc   (default)
GET /api/v1/products?sort_by=name&order=asc
```

`sort_by` is restricted to a whitelist enum (`name`, `price`, `created_at`) — any other value is rejected with a `422`, preventing arbitrary/unsafe column references.

---

## Searching

Keyword search matches (case-insensitively) across `name`, `description`, and `sku`:

```
GET /api/v1/products?keyword=phone
```

---

## API Examples

**Create a product**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/products \
  -H "Content-Type: application/json" \
  -d '{
        "name": "iPhone 15 Pro",
        "description": "Apple flagship phone",
        "sku": "IPH-15-PRO",
        "category": "Mobile",
        "brand": "Apple",
        "price": 999.99,
        "quantity": 25
      }'
# -> 201 Created
```

**List / filter / sort / paginate**

```bash
curl "http://127.0.0.1:8000/api/v1/products?category=Mobile&sort_by=price&order=desc&page=1&page_size=10"
# -> 200 OK
```

**Get a single product**

```bash
curl http://127.0.0.1:8000/api/v1/products/1
# -> 200 OK, or 404 if not found
```

**Update a product**

```bash
curl -X PUT http://127.0.0.1:8000/api/v1/products/1 \
  -H "Content-Type: application/json" \
  -d '{
        "name": "iPhone 15 Pro",
        "description": "Apple flagship phone - price drop",
        "sku": "IPH-15-PRO",
        "category": "Mobile",
        "brand": "Apple",
        "price": 899.99,
        "quantity": 20,
        "status": "ACTIVE"
      }'
# -> 200 OK
```

**Soft-delete a product**

```bash
curl -X DELETE http://127.0.0.1:8000/api/v1/products/1
# -> 204 No Content
```

---

## Error Responses

Every error, from every layer, returns the same envelope shape:

```json
{
  "success": false,
  "message": "Product not found",
  "error_code": "PRODUCT_NOT_FOUND",
  "timestamp": "2026-07-15T09:59:23.570777Z",
  "path": "/api/v1/products/99999",
  "details": null
}
```

| Scenario | Status | `error_code` |
|---|---|---|
| Product not found | 404 | `PRODUCT_NOT_FOUND` |
| Duplicate SKU | 409 | `DUPLICATE_SKU` |
| Business rule violated (e.g. reactivating a discontinued product) | 400 | `BUSINESS_VALIDATION_ERROR` |
| Request body/query fails schema validation | 422 | `VALIDATION_ERROR` (includes field-level `details`) |
| Database constraint conflict (race-condition duplicate, etc.) | 409 | `DATA_INTEGRITY_CONFLICT` |
| Unexpected database error | 500 | `DATABASE_ERROR` |
| Any other unhandled exception | 500 | `INTERNAL_SERVER_ERROR` |

---

## Manually Triggering an Error (Testing the Dashboard)

The live error dashboard (`/dashboard`) only shows **5xx-class errors** — the
ones `exceptions/handlers.py` treats as "something is actually broken"
(`storage_exception_handler`, `database_exception_handler`,
`global_exception_handler`). Expected 4xx business errors (product not
found, duplicate SKU, validation) are still logged, but deliberately never
recorded/broadcast to the dashboard — see `_record_error`'s docstring in
`app/exceptions/handlers.py`. That means the ways to trigger an error differ
depending on whether you want to see it on the dashboard or just check the
JSON response shape.

### 1. Fastest way: the built-in test route

There's a route wired up in `app/main.py` for exactly this purpose:

```bash
curl http://localhost:8000/__temp_test_boom__
```

This raises a plain `RuntimeError`, which falls through to
`global_exception_handler` (no more specific handler matches it) →
`INTERNAL_SERVER_ERROR`, 500. It gets persisted to `error_logs` and pushed
live to any open `/dashboard` tab via SSE. `include_in_schema=False` keeps
it out of the OpenAPI docs since it's a dev/testing aid, not a real endpoint.

### 2. Trigger a specific handler on purpose

| Want to see... | How to trigger it | Ends up on dashboard? |
|---|---|---|
| `INTERNAL_SERVER_ERROR` (generic 500) | `GET /__temp_test_boom__`, or any unhandled exception | Yes |
| `DATABASE_ERROR` (500) | Stop MySQL, then hit any DB-backed endpoint (e.g. `GET /api/v1/products`) | Yes |
| `IMAGE_STORAGE_ERROR` (502) | Set bad bucket credentials in `.env` with `S3_ENABLED=true`, then upload a product image | Yes |
| `PRODUCT_NOT_FOUND` (404) | `GET /api/v1/products/999999` | No (expected 4xx) |
| `DUPLICATE_SKU` (409) | `POST` a product with an existing `sku` | No (expected 4xx) |
| `VALIDATION_ERROR` (422) | `POST` a product with a missing/invalid field | No (expected 4xx) |
| `DATA_INTEGRITY_CONFLICT` (409) | Two concurrent requests racing to insert the same unique `sku` | No (expected 4xx-equivalent) |

### 3. Raise one from your own code

Anywhere in the service/repository layer, just `raise` — no try/except
needed at the call site, since `register_exception_handlers` (wired up once
in `main.py`) catches it at the top level:

```python
from app.exceptions.custom_exceptions import BusinessValidationException

raise BusinessValidationException("Cannot reactivate a discontinued product")
```

To add a brand-new business error type, add a subclass of `AppException` in
`app/exceptions/custom_exceptions.py` (set `status_code` and `error_code`,
call `super().__init__(message)`) — no changes to `handlers.py` are needed,
since it already handles the whole `AppException` hierarchy via one
registration (see that file's module docstring for why).

To force a *real* 500 for testing (e.g. to see it land on the dashboard)
without touching the test route, temporarily raise any plain exception
(`RuntimeError`, `ValueError`, etc.) from inside a route or service function
— anything that isn't a subclass of `AppException` falls through to
`global_exception_handler`.

---

## Running Tests

```bash
uv run pytest -v
```

- `tests/test_schemas.py` — fast, pure unit tests of Pydantic validation rules (no database).
- `tests/test_product_api.py` — full integration tests, driving the API over HTTP against a **dedicated, real MySQL test database** (`<MYSQL_DATABASE>_test`), created and torn down automatically per test session. Each individual test runs inside a transaction that's rolled back afterward, so tests never leak state into each other and never touch your development database.

No mocks, no SQLite, no in-memory fakes — the same MySQL engine that runs in production runs the tests.



an random pr for testing the Railway.com PR Environments like pre testing to deploye our changes in the seperate isolated environments