"""Alembic environment. Run with `alembic upgrade head` from the api folder."""

import asyncio
from typing import Any

from alembic import context
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.db import Base

# Model modules must be imported here so their tables are known to `Base.metadata`.

settings = get_settings()
schema = settings.db_schema


def include_name(
    name: str | None,
    type_: str,
    _parent_names: Any,
) -> bool:
    """Only look at our own schema; ignore everything else in the database."""
    if type_ == "schema":
        return name == schema
    return True


def run_migrations(connection: Connection) -> None:
    # The schema name is validated in Settings, so it is safe to place in SQL.
    connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
    connection.commit()

    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        version_table_schema=schema,
        include_schemas=True,
        include_name=include_name,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run() -> None:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline migrations are not supported; run against a database.")

asyncio.run(run())
