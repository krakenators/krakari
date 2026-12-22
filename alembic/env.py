import logging
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool, text

from app.config import get_settings

logger = logging.getLogger("alembic.env")
config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

database_url = os.environ.get("DATABASE_URL") or get_settings().database_url
if database_url:
    # Ensure SQLAlchemy uses psycopg v3 driver when given a standard postgresql:// URI
    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    config.set_main_option("sqlalchemy.url", database_url)

target_metadata = None


def _ensure_postgres_extensions(connection) -> None:
    """Idempotently enable required extensions on vanilla Postgres (safe no-op on managed CNPG)."""
    for ext, stmt in (
        ("vector", text("CREATE EXTENSION IF NOT EXISTS vector")),
        ("pg_trgm", text("CREATE EXTENSION IF NOT EXISTS pg_trgm")),
    ):
        try:
            with connection.begin_nested():
                connection.execute(stmt)
        except Exception as exc:
            logger.info("Skipping CREATE EXTENSION %s (likely pre-managed by DB operator): %s", ext, exc)
    # Widen alembic_version.version_num beyond default varchar(32) if table already exists
    try:
        with connection.begin_nested():
            connection.execute(
                text(
                    "DO $$ BEGIN "
                    "IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'alembic_version') THEN "
                    "ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128); "
                    "END IF; END $$;"
                )
            )
    except Exception as exc:
        logger.debug("Skipping alembic_version widen: %s", exc)


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        # Serialize concurrent initContainers (API + Worker pods) via session-level Postgres advisory lock.
        # Commit right after locking and extension creation so Alembic's own `begin_transaction()`
        # starts a clean top-level transaction and commits all migrations properly under SQLAlchemy 2.0.
        connection.execute(text("SELECT pg_advisory_lock(hashtext('family_brain_alembic'))"))
        connection.commit()
        try:
            _ensure_postgres_extensions(connection)
            connection.commit()
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
        finally:
            try:
                connection.rollback()
                connection.execute(text("SELECT pg_advisory_unlock(hashtext('family_brain_alembic'))"))
                connection.commit()
            except Exception:
                pass


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
