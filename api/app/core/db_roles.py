"""Who may touch the `app` schema, and the API's own database role.

Two logins share the database:

- the migrator (the schema's owner) runs migrations and operator commands;
- the API runs as `API_ROLE`, which can read and write rows in `app` and
  nothing else: no schema changes, no other schema, no `alembic_version`.

Every table in `app` also has row-level security turned on, with one policy
that lets `API_ROLE` see every row. No other role has a policy, so if the
schema were ever exposed through Supabase's Data API, the public keys built
into the apps would see no rows at all. The owner is not bound by row-level
security, so migrations and operator commands are unaffected.

A migration that adds a table must call `protect_table` for it; the test
`test_db_roles.py` fails otherwise.
"""

import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.db import SCHEMA

logger = logging.getLogger(__name__)

API_ROLE = "satmart_api"
API_POLICY = "satmart_api_all"
# Roles Supabase creates for its Data API and client keys. None of them may
# reach the `app` schema.
SUPABASE_ROLES = ("anon", "authenticated", "service_role")


def protect_table(table: str) -> list[str]:
    """SQL that turns on row-level security for one table and lets the API in."""
    qualified = f'"{SCHEMA}"."{table}"'
    return [
        f"ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY",
        f'DROP POLICY IF EXISTS "{API_POLICY}" ON {qualified}',
        f'CREATE POLICY "{API_POLICY}" ON {qualified} TO "{API_ROLE}" '
        "USING (true) WITH CHECK (true)",
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON {qualified} TO "{API_ROLE}"',
    ]


async def role_problem(connection: AsyncConnection) -> str | None:
    """Why the current login is too powerful for the API, or None if it is fine."""
    row = (
        await connection.execute(
            text(
                """
                SELECT r.rolname, r.rolsuper, r.rolbypassrls,
                       coalesce(n.nspowner = r.oid, false) AS owns_schema
                FROM pg_roles r
                LEFT JOIN pg_namespace n ON n.nspname = :schema
                WHERE r.rolname = current_user
                """
            ),
            {"schema": SCHEMA},
        )
    ).one()
    name, superuser, bypass_rls, owns_schema = row
    if superuser:
        return f"the API connects as {name}, a superuser"
    if owns_schema:
        return f"the API connects as {name}, which owns the {SCHEMA} schema"
    if bypass_rls:
        return f"the API connects as {name}, which bypasses row-level security"
    return None


async def refuse_powerful_login(engine: AsyncEngine) -> None:
    """Stops the API from starting with a login that could change the schema.

    A database that cannot be reached is only logged: /readyz reports it, and
    an instance that cannot start would not help.
    """
    try:
        async with engine.connect() as connection:
            problem = await role_problem(connection)
    except (OSError, SQLAlchemyError):
        logger.exception("could not check the database login at startup")
        return
    if problem:
        raise RuntimeError(
            f"Refusing to start: {problem}. Point the API's DATABASE_URL at the "
            f"{API_ROLE} login (deploy/README.md, 'Database logins')."
        )
