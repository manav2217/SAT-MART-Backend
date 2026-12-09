"""item name trigram index

Searching items by part of their name (`name ILIKE '%salt%'`) can use an index
only with pg_trgm. Without one, every search reads all of a store's items.

On Supabase the extension goes in the `extensions` schema, as Supabase
recommends; elsewhere that schema is created for it. If pg_trgm is already
installed in another schema, that one is used.

Revision ID: 4f0b695fefab
Revises: 209e40e50bbb
Create Date: 2026-12-10 01:00:00.000000
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "4f0b695fefab"
down_revision: str | None = "209e40e50bbb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_items_name_trgm"


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS extensions")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions")
    schema = op.get_bind().scalar(
        text(
            "SELECT n.nspname FROM pg_extension e "
            "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'pg_trgm'"
        )
    )
    op.execute(f'CREATE INDEX "{INDEX}" ON app.items USING gin (name "{schema}".gin_trgm_ops)')


def downgrade() -> None:
    # The extension stays: other schemas on the database may use it.
    op.execute(f'DROP INDEX IF EXISTS app."{INDEX}"')
