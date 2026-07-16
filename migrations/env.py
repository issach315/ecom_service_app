import sys
from logging.config import fileConfig
from pathlib import Path

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# --- Make the `app` package importable ------------------------------------
# Alembic runs this file as a standalone script, independent of how/where it
# was invoked from. `migrations/` sits at the project root (a sibling of
# `app/`, not nested inside it — see the Step 1 note on folder layout), so
# we explicitly add the project root to `sys.path` to guarantee `from
# app...` imports below always resolve, regardless of the current working
# directory the `alembic` command happens to be run from.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings  # noqa: E402
from app.models.base import Base  # noqa: E402
from app.models.error_log import ErrorLog  # noqa: E402,F401  (import registers ErrorLog on Base.metadata)
from app.models.product import Product  # noqa: E402,F401  (import registers Product on Base.metadata)

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# `target_metadata` is what Alembic diffs against the live database schema
# when generating a migration with `--autogenerate`. Every model must be
# imported above (even if "unused" by name in this file) so it registers
# itself on `Base.metadata` before this line executes — a model you forget
# to import here is a table Alembic will never know exists, and
# autogenerate will silently omit it from the migration.
target_metadata = Base.metadata

# We deliberately ignore whatever `sqlalchemy.url` is written in
# alembic.ini and instead pull the real connection string from our own
# typed `Settings` object. This keeps DB credentials defined in exactly one
# place — `.env`, read via `core/config.py` — instead of duplicated into a
# second config file that could drift out of sync (e.g. someone updates the
# MySQL password in .env but forgets alembic.ini still has the old one).
#
# Note this uses `sync_database_url` (the `pymysql` driver), not
# `async_database_url` (the `aiomysql` driver the running app uses) —
# explained in core/config.py: Alembic's migration runner is synchronous.
config.set_main_option("sqlalchemy.url", get_settings().sync_database_url)

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
