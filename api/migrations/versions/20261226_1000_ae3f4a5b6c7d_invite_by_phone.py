"""Invite staff by mobile number instead of email address.

Open invitations to an email address are cancelled: they can no longer be
accepted, because staff now sign in with their mobile number. The owner
invites those people again by number. Accepted and cancelled invitations stay
as history, without an address.

Revision ID: ae3f4a5b6c7d
Revises: 9d2e3f4a5b6c
Create Date: 2026-12-26 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ae3f4a5b6c7d"
down_revision: str | None = "9d2e3f4a5b6c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invitations", sa.Column("phone", sa.String(13), nullable=True), schema="app")
    op.execute(
        "UPDATE app.invitations SET revoked_at = now() "
        "WHERE accepted_at IS NULL AND revoked_at IS NULL"
    )
    op.drop_index("ix_invitations_email", table_name="invitations", schema="app")
    op.drop_column("invitations", "email", schema="app")
    op.create_index("ix_invitations_phone", "invitations", ["phone"], unique=False, schema="app")


def downgrade() -> None:
    op.drop_index("ix_invitations_phone", table_name="invitations", schema="app")
    op.add_column(
        "invitations",
        sa.Column("email", sa.String(320), nullable=False, server_default=""),
        schema="app",
    )
    op.alter_column("invitations", "email", server_default=None, schema="app")
    op.execute(
        "UPDATE app.invitations SET revoked_at = now() "
        "WHERE accepted_at IS NULL AND revoked_at IS NULL"
    )
    op.create_index("ix_invitations_email", "invitations", ["email"], unique=False, schema="app")
    op.drop_column("invitations", "phone", schema="app")
