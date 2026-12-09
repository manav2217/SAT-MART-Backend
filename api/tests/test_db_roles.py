"""The API's database role and row-level security on the `app` schema."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SCHEMA, Base
from app.core.db_roles import API_POLICY, API_ROLE, role_problem

VERSION_TABLE = "alembic_version"


async def _app_tables(session: AsyncSession) -> list[str]:
    rows = await session.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = :s ORDER BY 1"), {"s": SCHEMA}
    )
    return [name for (name,) in rows if name != VERSION_TABLE]


async def test_every_table_is_protected(owner_session: AsyncSession) -> None:
    """A migration that adds a table must call protect_table for it."""
    tables = await _app_tables(owner_session)
    assert set(tables) == {table.name for table in Base.metadata.sorted_tables}

    unprotected = (
        (
            await owner_session.execute(
                text(
                    """
                SELECT c.relname
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = :s AND c.relkind = 'r'
                  AND (NOT c.relrowsecurity OR NOT EXISTS (
                        SELECT FROM pg_policies p
                        WHERE p.schemaname = :s AND p.tablename = c.relname
                          AND p.policyname = :policy AND :role = ANY (p.roles)))
                  AND c.relname <> :version
                """
                ),
                {"s": SCHEMA, "policy": API_POLICY, "role": API_ROLE, "version": VERSION_TABLE},
            )
        )
        .scalars()
        .all()
    )
    assert unprotected == []

    for table in tables:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            allowed = await owner_session.scalar(
                text("SELECT has_table_privilege(:role, :table, :privilege)"),
                {"role": API_ROLE, "table": f"{SCHEMA}.{table}", "privilege": privilege},
            )
            assert allowed, f"{API_ROLE} lacks {privilege} on {table}"


async def test_the_api_role_cannot_change_the_schema(db_session: AsyncSession) -> None:
    with pytest.raises(DBAPIError, match="must be owner"):
        async with db_session.begin_nested():
            await db_session.execute(text(f'ALTER TABLE "{SCHEMA}".users ADD COLUMN x int'))
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db_session.begin_nested():
            await db_session.execute(text(f'CREATE TABLE "{SCHEMA}".sneaky (id int)'))


async def test_the_api_role_cannot_read_the_migration_version(db_session: AsyncSession) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db_session.begin_nested():
            await db_session.execute(text(f'SELECT * FROM "{SCHEMA}".{VERSION_TABLE}'))  # noqa: S608


async def test_another_role_cannot_reach_the_schema(owner_session: AsyncSession) -> None:
    """What Supabase's anon and authenticated roles get: nothing."""
    await owner_session.execute(text("CREATE ROLE satmart_outsider_test NOLOGIN"))
    await owner_session.execute(text("GRANT satmart_outsider_test TO CURRENT_USER"))
    await owner_session.execute(text("SET LOCAL ROLE satmart_outsider_test"))
    with pytest.raises(DBAPIError, match="permission denied for schema"):
        async with owner_session.begin_nested():
            await owner_session.execute(text(f'SELECT count(*) FROM "{SCHEMA}".users'))  # noqa: S608


async def test_the_startup_check_tells_owner_from_api(
    owner_session: AsyncSession, db_session: AsyncSession
) -> None:
    owner_problem = await role_problem(await owner_session.connection())
    assert owner_problem is not None
    assert await role_problem(await db_session.connection()) is None
