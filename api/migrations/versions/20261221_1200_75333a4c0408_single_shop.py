"""single shop

The API now serves one shop (SAT MART) instead of many businesses with many
stores. This removes the `tenants` and `stores` tables and every `tenant_id`
and `store_id` column:

- `store_settings` becomes `shop_settings`, one row (id 1) that also holds the
  shop's name and timezone, taken from the old store row;
- `memberships` and `invitations` are staff roles at the shop, one per user;
- `order_counters` keeps its last number in one row (id 1);
- uniqueness that was per store (order numbers, billing-software codes,
  idempotency keys) is now over the whole table.

Existing rows are kept. It refuses to run if the database has more than one
store, because their data cannot be merged safely.

There is no way back: downgrading raises. Restore a backup taken before the
upgrade instead.

Revision ID: 75333a4c0408
Revises: 4f0b695fefab
Create Date: 2026-12-21 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from app.core.db_roles import protect_table

revision: str = "75333a4c0408"
down_revision: str | None = "4f0b695fefab"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Tables that carried both tenant_id and store_id. Children of `categories`
# come first: dropping their store_id also drops their (category_id, store_id)
# foreign keys, which `categories`' (id, store_id) key is referenced by.
SCOPED_TABLES = (
    "items",
    "banners",
    "categories",
    "orders",
    "payments",
    "agent_keys",
    "sync_runs",
    "staff_notices",
    "memberships",
    "invitations",
)

RULE_COLUMNS = (
    "phone",
    "address",
    "is_open",
    "delivery_enabled",
    "pickup_enabled",
    "cod_enabled",
    "online_payment_enabled",
    "delivery_fee_paise",
    "free_delivery_above_paise",
    "min_order_paise",
    "delivery_pincodes",
    "payment_window_minutes",
    "created_at",
    "updated_at",
)


def upgrade() -> None:
    bind = op.get_bind()
    stores = bind.scalar(text("SELECT count(*) FROM app.stores"))
    if stores and stores > 1:
        raise RuntimeError(
            f"The database has {stores} stores. This migration keeps one shop and cannot "
            "merge several. Delete the stores that are not needed first."
        )

    # --- the shop's settings: one row ---------------------------------------
    op.execute(
        """
        CREATE TABLE app.shop_settings (
            id smallint NOT NULL,
            name varchar(200) DEFAULT 'SAT MART' NOT NULL,
            timezone varchar(64) DEFAULT 'Asia/Kolkata' NOT NULL,
            phone varchar(32),
            address varchar(500),
            is_open boolean DEFAULT true NOT NULL,
            delivery_enabled boolean DEFAULT true NOT NULL,
            pickup_enabled boolean DEFAULT true NOT NULL,
            cod_enabled boolean DEFAULT true NOT NULL,
            online_payment_enabled boolean DEFAULT true NOT NULL,
            delivery_fee_paise bigint DEFAULT 0 NOT NULL,
            free_delivery_above_paise bigint,
            min_order_paise bigint DEFAULT 0 NOT NULL,
            delivery_pincodes varchar(10)[] DEFAULT '{}' NOT NULL,
            payment_window_minutes integer DEFAULT 15 NOT NULL,
            created_at timestamptz DEFAULT now() NOT NULL,
            updated_at timestamptz DEFAULT now() NOT NULL,
            CONSTRAINT pk_shop_settings PRIMARY KEY (id),
            CONSTRAINT ck_shop_settings_single_row CHECK (id = 1),
            CONSTRAINT ck_shop_settings_delivery_fee_not_negative
                CHECK (delivery_fee_paise >= 0),
            CONSTRAINT ck_shop_settings_min_order_not_negative CHECK (min_order_paise >= 0),
            CONSTRAINT ck_shop_settings_payment_window_in_range
                CHECK (payment_window_minutes BETWEEN 5 AND 120)
        )
        """
    )
    op.execute("INSERT INTO app.shop_settings (id) VALUES (1)")
    op.execute(
        "UPDATE app.shop_settings SET name = s.name, timezone = s.timezone FROM app.stores s"
    )
    assignments = ", ".join(f"{column} = old.{column}" for column in RULE_COLUMNS)
    op.execute(f"UPDATE app.shop_settings SET {assignments} FROM app.store_settings old")  # noqa: S608 - constants only
    for statement in protect_table("shop_settings"):
        op.execute(statement)
    op.execute("DROP TABLE app.store_settings")

    # --- the order counter: one row ------------------------------------------
    op.execute("ALTER TABLE app.order_counters ADD COLUMN id smallint DEFAULT 1 NOT NULL")
    op.execute("ALTER TABLE app.order_counters DROP COLUMN store_id")
    op.execute("ALTER TABLE app.order_counters ALTER COLUMN id DROP DEFAULT")
    op.execute("ALTER TABLE app.order_counters ADD CONSTRAINT pk_order_counters PRIMARY KEY (id)")
    op.execute(
        "ALTER TABLE app.order_counters ADD CONSTRAINT ck_order_counters_single_row CHECK (id = 1)"
    )

    # --- every tenant_id and store_id ----------------------------------------
    # Dropping a column also drops the indexes, unique keys and foreign keys
    # that include it.
    for table in SCOPED_TABLES:
        op.execute(f"ALTER TABLE app.{table} DROP COLUMN tenant_id, DROP COLUMN store_id")
    op.execute("ALTER TABLE app.app_errors DROP COLUMN store_id")
    op.execute("DROP TABLE app.stores")
    op.execute("DROP TABLE app.tenants")

    # --- what used to be per store, now over the whole table -----------------
    for statement in (
        "ALTER TABLE app.categories ADD CONSTRAINT uq_categories_external_id UNIQUE (external_id)",
        "CREATE INDEX ix_categories_sort_order ON app.categories (sort_order, name)",
        "ALTER TABLE app.items ADD CONSTRAINT uq_items_external_id UNIQUE (external_id)",
        "ALTER TABLE app.items ADD CONSTRAINT fk_items_category_id_categories "
        "FOREIGN KEY (category_id) REFERENCES app.categories (id)",
        "CREATE INDEX ix_items_name_id ON app.items (name, id)",
        "CREATE INDEX ix_items_category_id ON app.items (category_id)",
        "CREATE INDEX ix_items_barcode ON app.items (barcode)",
        "ALTER TABLE app.banners ADD CONSTRAINT fk_banners_category_id_categories "
        "FOREIGN KEY (category_id) REFERENCES app.categories (id)",
        "CREATE INDEX ix_banners_sort_order ON app.banners (sort_order)",
        "ALTER TABLE app.orders ADD CONSTRAINT uq_orders_order_no UNIQUE (order_no)",
        "ALTER TABLE app.orders ADD CONSTRAINT uq_orders_user_id_idempotency_key "
        "UNIQUE (user_id, idempotency_key)",
        "CREATE INDEX ix_orders_status_created_at ON app.orders (status, created_at)",
        "CREATE INDEX ix_sync_runs_started_at ON app.sync_runs (started_at)",
        # One staff role per person. The unique key's index replaces the plain one.
        "DROP INDEX app.ix_memberships_user_id",
        "ALTER TABLE app.memberships ADD CONSTRAINT uq_memberships_user_id UNIQUE (user_id)",
    ):
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError(
        "single shop cannot be undone: the tenants and stores it removed are gone. "
        "Restore the backup taken before the upgrade."
    )
