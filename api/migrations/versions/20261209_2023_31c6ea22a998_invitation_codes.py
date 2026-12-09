"""invitation codes

Revision ID: 31c6ea22a998
Revises: 6823c685ffc6
Create Date: 2026-12-09 20:23:59.431528
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "31c6ea22a998"
down_revision: str | None = "6823c685ffc6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "invitations", sa.Column("code_hash", sa.String(length=64), nullable=True), schema="app"
    )


def downgrade() -> None:
    op.drop_column("invitations", "code_hash", schema="app")
