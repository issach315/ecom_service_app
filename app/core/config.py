"""
Typed application configuration, loaded from environment variables / .env.

Why this file exists
---------------------
Every real application needs values that differ between environments: DB
credentials, debug flags, allowed CORS origins, etc. Two bad ways to handle
this that you'll see in tutorials:

  1. Hardcode them in source code.
     -> Secrets end up in git history. Can't run the same code against a
        different DB without editing and redeploying source.

  2. Read `os.environ["MYSQL_PASSWORD"]` scattered across many files.
     -> No validation (a typo'd port number like "3306x" blows up deep in
        a request, not at startup). No single place to see what
        configuration the app depends on. No type hints/autocomplete.

`pydantic-settings` solves both: we declare a `Settings` class with typed
fields, Pydantic reads matching environment variables (and a local `.env`
file) at startup, coerces/validates them, and gives us a normal typed Python
object to import everywhere else. If something required is missing or
malformed, the app crashes immediately on startup with a precise error
message — this is the "fail fast" principle, and it's far better than a
production incident three hours into a deploy.
"""

from functools import lru_cache

from pydantic import SecretStr, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.constants import API_V1_PREFIX


class Settings(BaseSettings):
    """
    Central application settings.

    Every attribute here maps to an environment variable of the same name
    (case-insensitive, configured below). Pydantic validates each one
    against its type hint the moment the class is instantiated.
    """

    # `model_config` replaces the old Pydantic v1 `class Config:` inner class.
    # This is Pydantic v2 syntax throughout this project.
    model_config = SettingsConfigDict(
        env_file=".env",              # Local dev convenience: load variables from this file.
        env_file_encoding="utf-8",
        case_sensitive=False,          # MYSQL_HOST and mysql_host are treated the same.
        extra="ignore",                # Ignore unrelated env vars instead of raising on them.
    )

    # --- Application metadata ------------------------------------------
    app_name: str = "Product Management API"
    app_version: str = "0.1.0"
    debug: bool = False
    api_v1_prefix: str = API_V1_PREFIX

    # --- MySQL connection ------------------------------------------------
    # Split into individual fields (rather than one raw DATABASE_URL string)
    # so each piece is independently typed and validated — e.g. `mysql_port`
    # must be a valid int, not just "whatever string someone pasted".
    mysql_host: str = "localhost"
    mysql_port: int = 3306
    mysql_user: str = "root"
    # SecretStr prevents the password from ever appearing in plaintext in
    # logs, tracebacks, or `repr(settings)` — it prints as `SecretStr('**********')`.
    # You must explicitly call `.get_secret_value()` to read the real value,
    # which makes accidental leaks (e.g. `logger.info(f"{settings}")`) far less likely.
    mysql_password: SecretStr = SecretStr("")
    mysql_database: str = "ecommerce_db"

    # --- SQLAlchemy connection pool tuning --------------------------------
    # Explained fully in core/database.py, where these are consumed.
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_recycle_seconds: int = 1800  # Recycle connections before MySQL's own idle timeout closes them.
    db_echo_sql: bool = False  # If True, SQLAlchemy logs every SQL statement — useful in dev, noisy in prod.

    # --- Redis / caching ---------------------------------------------------
    # `cache_enabled` is a single kill switch: set CACHE_ENABLED=false in any
    # environment without a reachable Redis (or to rule caching in/out while
    # debugging) and the app falls back to hitting MySQL for every request,
    # with no code changes. Even when enabled, every cache operation is
    # fail-open (see repositories/product_cache.py) — a Redis outage
    # degrades performance, it never turns into a 500.
    cache_enabled: bool = True
    redis_url: str = "redis://localhost:6379/1"
    cache_product_ttl_seconds: int = 300  # Single-product cache entries: 5 minutes.
    cache_list_ttl_seconds: int = 60  # List/search pages: shorter, since they're cheaper to get "slightly stale" wrong on.

    # --- S3-compatible object storage (Railway Bucket) ---------------------
    # Same kill-switch pattern as `cache_enabled`: `s3_enabled=False` (the
    # default) means the app boots and runs fine with zero bucket
    # configuration — every endpoint except image upload works normally, and
    # image upload fails clean with a 503 (ImageStorageUnavailableException)
    # instead of the app crashing on startup for lack of credentials.
    s3_enabled: bool = False
    s3_endpoint_url: str = ""
    s3_access_key_id: str = ""
    # SecretStr for the same reason as `mysql_password` above — never let
    # this print in a log line or traceback by accident.
    s3_secret_access_key: SecretStr = SecretStr("")
    s3_bucket_name: str = ""
    # Railway Buckets (and most S3-compatible providers outside real AWS)
    # don't use AWS regions meaningfully, but boto3's client still requires
    # *some* region_name to be set, so "auto" is a safe, conventional default.
    s3_region: str = "auto"
    # The base URL clients use to actually fetch an uploaded image (e.g.
    # Railway's public bucket domain). Deliberately separate from
    # `s3_endpoint_url`: the endpoint the app's boto3 client talks to for
    # PutObject/DeleteObject calls is often a different (sometimes
    # internal-only) URL than the one a browser uses to GET the object back.
    s3_public_url_base: str = ""

    # --- CORS --------------------------------------------------------------
    # A comma-separated string in .env (e.g. "http://localhost:3000,http://localhost:5173"),
    # parsed into a list by the computed field below.
    cors_allowed_origins: str = "http://localhost:3000"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cors_origins_list(self) -> list[str]:
        """Split the comma-separated CORS origins string into a list for FastAPI's CORSMiddleware."""
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def async_database_url(self) -> str:
        """
        Build the SQLAlchemy async connection URL used by the running application.

        Format: mysql+aiomysql://user:password@host:port/database
        The `+aiomysql` part tells SQLAlchemy which DBAPI driver to use —
        this is what makes our engine non-blocking under FastAPI's event loop.
        """
        password = self.mysql_password.get_secret_value()
        return (
            f"mysql+aiomysql://{self.mysql_user}:{password}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}"
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sync_database_url(self) -> str:
        """
        Build the SQLAlchemy *sync* connection URL, used only by Alembic.

        Why a second URL: Alembic's migration runner is built around
        synchronous execution. Rather than wrestling Alembic into async mode
        (possible, but adds complexity for little benefit in a migration
        tool that only runs at deploy time, not under request load), we give
        it the sync `pymysql` driver instead. The running application never
        uses this URL — only `migrations/env.py` does.
        """
        password = self.mysql_password.get_secret_value()
        return (
            f"mysql+pymysql://{self.mysql_user}:{password}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}"
        )


@lru_cache
def get_settings() -> Settings:
    """
    Return a cached, process-wide singleton `Settings` instance.

    Why a function + lru_cache instead of just `settings = Settings()` at
    module level:

    1. Testability — FastAPI's dependency injection lets tests override this
       exact function (`app.dependency_overrides[get_settings] = ...`) to
       inject different settings (e.g. a test database) without monkeypatching
       a module-level global.
    2. Explicitness — every place that needs settings asks for them via DI
       (`settings: Settings = Depends(get_settings)`), making the dependency
       visible in function signatures instead of hidden as an implicit import.

    `lru_cache` (maxsize defaults to 128, but this function takes no
    arguments so there's only ever one cached entry) ensures the `.env` file
    is parsed exactly once per process, not on every single request — instantiating
    `Settings()` repeatedly would re-read and re-validate the environment
    every time, which is wasted work for values that never change at runtime.

    Common mistake: forgetting `@lru_cache` and calling `Settings()` directly
    inside a route function. It "works," but re-parses environment variables
    on every request — harmless functionally, but wasteful and, in stricter
    setups where env parsing has side effects, can cause bugs.
    """
    return Settings()
