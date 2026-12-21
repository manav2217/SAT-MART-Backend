"""refunds

Online payments are given back through Razorpay by itself. Each refund is a
row here, at most one per Razorpay payment (`provider_payment_id` is unique),
so the same money can never be refunded twice.

Only a table is added; the API that is running keeps working while this runs.

Revision ID: 9d2e3f4a5b6c
Revises: 8c1d2e3f4a5b
Create Date: 2026-12-21 14:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from app.core.db_roles import protect_table

revision: str = "9d2e3f4a5b6c"
down_revision: str | None = "8c1d2e3f4a5b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE app.refunds (
            id uuid NOT NULL,
            order_id uuid NOT NULL,
            provider_payment_id varchar(64) NOT NULL,
            amount_paise bigint NOT NULL,
            reason varchar(20) NOT NULL,
            status varchar(20) NOT NULL DEFAULT 'queued',
            provider_refund_id varchar(64),
            attempts integer NOT NULL DEFAULT 0,
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            last_error varchar(300),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT pk_refunds PRIMARY KEY (id),
            CONSTRAINT fk_refunds_order_id_orders FOREIGN KEY (order_id)
                REFERENCES app.orders (id) ON DELETE CASCADE,
            CONSTRAINT uq_refunds_provider_payment_id UNIQUE (provider_payment_id),
            CONSTRAINT ck_refunds_amount_positive CHECK (amount_paise > 0),
            CONSTRAINT ck_refunds_refund_reason CHECK (reason IN ('cancelled', 'paid_twice')),
            CONSTRAINT ck_refunds_refund_status CHECK (
                status IN ('queued', 'sending', 'started', 'processed', 'failed', 'manual')
            )
        )
        """
    )
    op.execute("CREATE INDEX ix_refunds_order_id ON app.refunds (order_id)")
    op.execute(
        "CREATE INDEX ix_refunds_due ON app.refunds (next_attempt_at) "
        "WHERE status IN ('queued', 'sending', 'started')"
    )
    for statement in protect_table("refunds"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE app.refunds")
