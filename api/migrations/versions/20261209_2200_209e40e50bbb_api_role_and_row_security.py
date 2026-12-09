"""api role and row security

The API gets its own role, `satmart_api`, that can only read and write rows in
`app`. Every table gets row-level security with a policy for that role only,
and Supabase's client roles lose any access to the schema. See
app/core/db_roles.py.

The role is created without a login. Giving it a password is a one-time step
by hand (deploy/README.md, "Database logins"), so no password is in the code.

Revision ID: 209e40e50bbb
Revises: 31c6ea22a998
Create Date: 2026-12-09 22:00:00.000000
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from app.core.db import SCHEMA
from app.core.db_roles import API_POLICY, API_ROLE, SUPABASE_ROLES, protect_table

revision: str = "209e40e50bbb"
down_revision: str | None = "31c6ea22a998"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VERSION_TABLE = "alembic_version"


def _tables() -> list[str]:
    rows = op.get_bind().execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = :schema ORDER BY tablename"),
        {"schema": SCHEMA},
    )
    return [name for (name,) in rows if name != VERSION_TABLE]


def upgrade() -> None:
    # Roles belong to the whole database server, so another database there may
    # have created it already.
    op.execute(
        f"""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{API_ROLE}') THEN
                CREATE ROLE "{API_ROLE}" NOLOGIN NOINHERIT;
            END IF;
        END $$
        """
    )
    op.execute(f'REVOKE ALL ON SCHEMA "{SCHEMA}" FROM PUBLIC')
    op.execute(f'GRANT USAGE ON SCHEMA "{SCHEMA}" TO "{API_ROLE}"')
    op.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{SCHEMA}" TO "{API_ROLE}"')
    # Tables the migrator creates later get the same grants; row-level
    # security for them still needs protect_table in their migration.
    op.execute(
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{SCHEMA}" '
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{API_ROLE}"'
    )
    op.execute(
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{SCHEMA}" '
        f'GRANT USAGE, SELECT ON SEQUENCES TO "{API_ROLE}"'
    )
    for table in _tables():
        for statement in protect_table(table):
            op.execute(statement)
    # The version table: row-level security with no policy, so only the owner
    # (the migrator) sees it.
    op.execute(f'ALTER TABLE "{SCHEMA}"."{VERSION_TABLE}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'REVOKE ALL ON "{SCHEMA}"."{VERSION_TABLE}" FROM "{API_ROLE}"')

    # Supabase's client roles exist only on Supabase; elsewhere this does nothing.
    roles = ", ".join(f"'{role}'" for role in SUPABASE_ROLES)
    op.execute(
        f"""
        DO $$ DECLARE r text; BEGIN
            FOR r IN SELECT rolname FROM pg_roles WHERE rolname IN ({roles}) LOOP
                EXECUTE format('REVOKE ALL ON SCHEMA "{SCHEMA}" FROM %I', r);
                EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA "{SCHEMA}" FROM %I', r);
                EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA "{SCHEMA}" FROM %I', r);
                EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA "{SCHEMA}" FROM %I', r);
            END LOOP;
        END $$
        """  # noqa: S608 - only constants from app.core.db_roles
    )


def downgrade() -> None:
    # The role itself stays: other databases on the server may use it, and
    # the API's login may still point at it.
    for table in _tables():
        op.execute(f'DROP POLICY IF EXISTS "{API_POLICY}" ON "{SCHEMA}"."{table}"')
        op.execute(f'ALTER TABLE "{SCHEMA}"."{table}" DISABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{SCHEMA}"."{VERSION_TABLE}" DISABLE ROW LEVEL SECURITY')
    op.execute(
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{SCHEMA}" '
        f'REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM "{API_ROLE}"'
    )
    sequences = f'REVOKE USAGE, SELECT ON SEQUENCES FROM "{API_ROLE}"'  # noqa: S608
    op.execute(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{SCHEMA}" {sequences}')
    op.execute(f'REVOKE ALL ON ALL TABLES IN SCHEMA "{SCHEMA}" FROM "{API_ROLE}"')
    op.execute(f'REVOKE ALL ON ALL SEQUENCES IN SCHEMA "{SCHEMA}" FROM "{API_ROLE}"')
    op.execute(f'REVOKE ALL ON SCHEMA "{SCHEMA}" FROM "{API_ROLE}"')
