"""opening hours

The shop gets opening hours, the same every day: 10:00 to 22:00 unless the
owner changes them. Orders placed outside them are still taken; each such
order records when the shop opens and starts on it (`scheduled_for`).

Only columns are added, with defaults, so the API that is running keeps
working while this runs.

Revision ID: 8c1d2e3f4a5b
Revises: 75333a4c0408
Create Date: 2026-12-21 13:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "8c1d2e3f4a5b"
down_revision: str | None = "75333a4c0408"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE app.shop_settings
            ADD COLUMN opens_at time NOT NULL DEFAULT '10:00',
            ADD COLUMN closes_at time NOT NULL DEFAULT '22:00',
            ADD CONSTRAINT ck_shop_settings_hours_not_empty CHECK (opens_at <> closes_at)
        """
    )
    op.execute("ALTER TABLE app.orders ADD COLUMN scheduled_for timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE app.orders DROP COLUMN scheduled_for")
    op.execute(
        """
        ALTER TABLE app.shop_settings
            DROP CONSTRAINT ck_shop_settings_hours_not_empty,
            DROP COLUMN closes_at,
            DROP COLUMN opens_at
        """
    )
