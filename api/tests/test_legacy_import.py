"""The one-off import from the old Supabase tables.

Each test builds a copy of the old tables (their final shape, after every old
migration) in throwaway schemas, fills them with a small shop, and imports it.
"""

from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import Banner, Category, Item
from app.modules.identity.models import User
from app.modules.legacy_import.importer import ImportRefused, ImportReport, import_legacy
from app.modules.notifications.models import DeviceToken, StaffNotice
from app.modules.orders.models import Order, OrderCounter, OrderEvent, OrderItem
from app.modules.payments.models import Payment
from app.modules.tenancy import service as tenancy_service
from app.modules.tenancy.models import Membership, Store, StoreSettings
from tests.conftest import FakeMediaStorage, as_user

OWNER = UUID("00000000-0000-4000-8000-000000000001")
STAFF = UUID("00000000-0000-4000-8000-000000000002")
RIDER = UUID("00000000-0000-4000-8000-000000000003")
ASHA = UUID("00000000-0000-4000-8000-000000000004")  # a customer with a profile
RAVI = UUID("00000000-0000-4000-8000-000000000005")  # signed up, no profile row

GROCERY = UUID("10000000-0000-4000-8000-000000000001")
SNACKS = UUID("10000000-0000-4000-8000-000000000002")
RICE = UUID("20000000-0000-4000-8000-000000000001")
CHIPS = UUID("20000000-0000-4000-8000-000000000002")
SOAP = UUID("20000000-0000-4000-8000-000000000003")
HOME = UUID("30000000-0000-4000-8000-000000000001")
DONE = UUID("40000000-0000-4000-8000-000000000001")
UNPAID = UUID("40000000-0000-4000-8000-000000000002")
CANCELLED = UUID("40000000-0000-4000-8000-000000000003")

OLD_BUCKET = "https://old.test/storage/v1/object/public/product-images/"
JPEG = b"\xff\xd8\xff" + b"jpeg" * 10
PNG = b"\x89PNG\r\n\x1a\n" + b"png" * 10
IMAGES = {
    "https://old.test/storage/v1/object/public/product-images/rice.jpg": JPEG,
    "https://old.test/storage/v1/object/public/product-images/grocery.png": PNG,
    "https://old.test/storage/v1/object/public/product-images/banner1.jpg": JPEG,
    # banner2.jpg is gone from the bucket.
}

OLD_SCHEMA = """
CREATE SCHEMA legacy_auth;
CREATE TABLE legacy_auth.users (
  id uuid PRIMARY KEY, phone text, email text, created_at timestamptz);
CREATE SCHEMA legacy;
CREATE TABLE legacy.profiles (
  id uuid PRIMARY KEY REFERENCES legacy_auth.users (id), full_name text, phone text,
  email text, role text NOT NULL DEFAULT 'customer',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE legacy.store_settings (
  id int PRIMARY KEY DEFAULT 1, store_name text NOT NULL DEFAULT 'SAT MART', phone text,
  address text, is_open boolean NOT NULL DEFAULT true,
  delivery_enabled boolean NOT NULL DEFAULT true, pickup_enabled boolean NOT NULL DEFAULT true,
  cod_enabled boolean NOT NULL DEFAULT true,
  online_payment_enabled boolean NOT NULL DEFAULT true,
  delivery_fee numeric(10, 2) NOT NULL DEFAULT 20,
  free_delivery_above numeric(10, 2) DEFAULT 499,
  min_order_amount numeric(10, 2) NOT NULL DEFAULT 0,
  delivery_pincodes text[] NOT NULL DEFAULT '{}',
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE legacy.categories (
  id uuid PRIMARY KEY, external_id text UNIQUE, name text NOT NULL, image_url text,
  sort_order int NOT NULL DEFAULT 0, is_active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE legacy.items (
  id uuid PRIMARY KEY, external_id text UNIQUE, barcode text, name text NOT NULL,
  description text, category_id uuid REFERENCES legacy.categories (id), brand text, unit text,
  mrp numeric(10, 2) NOT NULL DEFAULT 0, price numeric(10, 2) NOT NULL DEFAULT 0,
  stock numeric(12, 3) NOT NULL DEFAULT 0, gst_rate numeric(5, 2) NOT NULL DEFAULT 0,
  image_url text, is_active boolean NOT NULL DEFAULT true,
  is_featured boolean NOT NULL DEFAULT false, discontinued boolean NOT NULL DEFAULT false,
  source text NOT NULL DEFAULT 'manual', synced_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE legacy.banners (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), title text, image_url text NOT NULL,
  category_id uuid REFERENCES legacy.categories (id), sort_order int NOT NULL DEFAULT 0,
  is_active boolean NOT NULL DEFAULT true, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE legacy.addresses (
  id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES legacy_auth.users (id),
  label text NOT NULL DEFAULT 'Home', recipient_name text NOT NULL, phone text NOT NULL,
  line1 text NOT NULL, line2 text, landmark text, city text NOT NULL, pincode text NOT NULL,
  is_default boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
  state text);
CREATE TABLE legacy.orders (
  id uuid PRIMARY KEY, order_no bigint NOT NULL UNIQUE,
  user_id uuid NOT NULL REFERENCES legacy_auth.users (id), status text NOT NULL,
  fulfillment text NOT NULL, payment_method text NOT NULL,
  payment_status text NOT NULL DEFAULT 'pending',
  subtotal numeric(12, 2) NOT NULL DEFAULT 0, delivery_fee numeric(12, 2) NOT NULL DEFAULT 0,
  total numeric(12, 2) NOT NULL DEFAULT 0, address jsonb, customer_name text,
  customer_phone text, notes text, created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE legacy.order_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  order_id uuid NOT NULL REFERENCES legacy.orders (id),
  item_id uuid REFERENCES legacy.items (id), name text NOT NULL, unit text,
  price numeric(10, 2) NOT NULL, mrp numeric(10, 2) NOT NULL DEFAULT 0,
  qty numeric(12, 3) NOT NULL, line_total numeric(12, 2) NOT NULL);
CREATE TABLE legacy.payments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  order_id uuid NOT NULL REFERENCES legacy.orders (id),
  provider text NOT NULL DEFAULT 'razorpay', provider_order_id text UNIQUE,
  provider_payment_id text, amount numeric(12, 2) NOT NULL,
  status text NOT NULL DEFAULT 'created', raw jsonb,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE legacy.staff_notifications (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now(), kind text NOT NULL,
  order_id uuid REFERENCES legacy.orders (id), title text NOT NULL, body text,
  read_at timestamptz);
CREATE TABLE legacy.device_tokens (
  token text PRIMARY KEY, user_id uuid NOT NULL REFERENCES legacy_auth.users (id),
  app text NOT NULL, platform text, updated_at timestamptz NOT NULL DEFAULT now());
"""

OLD_DATA = f"""
INSERT INTO legacy_auth.users (id, phone, email, created_at) VALUES
  ('{OWNER}', NULL, 'owner@satmart.test', '2026-11-20T10:00:00Z'),
  ('{STAFF}', NULL, 'staff@satmart.test', '2026-11-21T10:00:00Z'),
  ('{RIDER}', '919800000003', NULL, '2026-11-22T10:00:00Z'),
  ('{ASHA}', '919800000004', NULL, '2026-11-23T10:00:00Z'),
  ('{RAVI}', '919800000005', '', '2026-11-24T10:00:00Z');
INSERT INTO legacy.profiles (id, full_name, phone, email, role, created_at) VALUES
  ('{OWNER}', 'Shop Owner', NULL, 'owner@satmart.test', 'owner', '2026-11-20T10:00:00Z'),
  ('{STAFF}', 'Counter Staff', NULL, 'staff@satmart.test', 'staff', '2026-11-21T10:00:00Z'),
  ('{RIDER}', 'Rider', '919800000003', NULL, 'delivery', '2026-11-22T10:00:00Z'),
  ('{ASHA}', 'Asha', '919800000004', NULL, 'customer', '2026-11-23T10:00:00Z');
INSERT INTO legacy.store_settings (id, store_name, phone, address, delivery_fee,
    free_delivery_above, min_order_amount, delivery_pincodes, cod_enabled)
  VALUES (1, 'SAT MART Ahmedabad', '9800000000', 'Main Road', 25.50, 499.00, 99.00,
    '{{380001,380002}}', false);
INSERT INTO legacy.categories (id, external_id, name, image_url, sort_order, created_at) VALUES
  ('{GROCERY}', 'G1', 'Grocery',
   'https://old.test/storage/v1/object/public/product-images/grocery.png', 1,
   '2026-11-25T08:00:00Z'),
  ('{SNACKS}', NULL, 'Snacks', NULL, 2, '2026-11-25T09:00:00Z');
INSERT INTO legacy.items (id, external_id, name, category_id, unit, mrp, price, stock, gst_rate,
    image_url, is_featured, source, synced_at, created_at) VALUES
  ('{RICE}', 'TOC-1', 'Basmati Rice 1kg', '{GROCERY}', 'kg', 150.00, 129.50, 40.000, 5,
   'https://old.test/storage/v1/object/public/product-images/rice.jpg', true, 'turnover',
   '2026-12-01T06:00:00Z', '2026-11-26T08:00:00Z'),
  ('{CHIPS}', 'TOC-2', 'Masala Chips', '{SNACKS}', 'pc', 20.00, 20.00, 3.000, 12, NULL,
   false, 'turnover', '2026-12-01T06:00:00Z', '2026-11-26T09:00:00Z'),
  ('{SOAP}', NULL, 'Neem Soap', NULL, 'pc', 35.00, 30.00, 0.000, 18, '', false, 'manual',
   NULL, '2026-11-26T10:00:00Z');
INSERT INTO legacy.banners (title, image_url, category_id, sort_order, created_at) VALUES
  ('Diwali offers', 'https://old.test/storage/v1/object/public/product-images/banner1.jpg',
   '{GROCERY}', 1, '2026-11-27T08:00:00Z'),
  ('Old banner', 'https://old.test/storage/v1/object/public/product-images/banner2.jpg',
   NULL, 2, '2026-11-27T09:00:00Z');
INSERT INTO legacy.addresses (id, user_id, label, recipient_name, phone, line1, city, pincode,
    is_default, state, created_at) VALUES
  ('{HOME}', '{ASHA}', 'Home', 'Asha', '9800000004', '12 Lake View', 'Ahmedabad', '380001',
   true, 'Gujarat', '2026-11-28T08:00:00Z'),
  (gen_random_uuid(), '{ASHA}', 'Work', 'Asha', '9800000004', 'Office Park', 'Ahmedabad',
   '380002', false, NULL, '2026-11-28T09:00:00Z');
INSERT INTO legacy.orders (id, order_no, user_id, status, fulfillment, payment_method,
    payment_status, subtotal, delivery_fee, total, address, customer_name, customer_phone,
    notes, created_at, updated_at) VALUES
  ('{DONE}', 1001, '{ASHA}', 'completed', 'delivery', 'cod', 'paid', 299.00, 25.50, 324.50,
   jsonb_build_object('id', '{HOME}', 'user_id', '{ASHA}', 'label', 'Home',
     'recipient_name', 'Asha', 'phone', '9800000004', 'line1', '12 Lake View',
     'line2', NULL, 'landmark', NULL, 'city', 'Ahmedabad', 'pincode', '380001',
     'is_default', true, 'created_at', '2026-11-28T08:00:00Z'),
   'Asha', '9800000004', 'Ring the bell', '2026-11-29T08:00:00Z', '2026-11-29T12:00:00Z'),
  ('{UNPAID}', 1002, '{ASHA}', 'pending_payment', 'pickup', 'online', 'pending', 129.50, 0,
   129.50, NULL, 'Asha', '9800000004', NULL, '2026-12-08T10:00:00Z', '2026-12-08T10:00:00Z'),
  ('{CANCELLED}', 1003, '{RAVI}', 'cancelled', 'pickup', 'cod', 'pending', 40.00, 0, 40.00,
   NULL, NULL, '919800000005', NULL, '2026-12-08T11:00:00Z', '2026-12-08T11:30:00Z');
INSERT INTO legacy.order_items (order_id, item_id, name, unit, price, mrp, qty, line_total)
  VALUES
  ('{DONE}', '{RICE}', 'Basmati Rice 1kg', 'kg', 129.50, 150.00, 2.000, 259.00),
  ('{DONE}', NULL, 'Old Biscuits', 'pc', 10.00, 10.00, 4.000, 40.00),
  ('{UNPAID}', '{RICE}', 'Basmati Rice 1kg', 'kg', 129.50, 150.00, 1.000, 129.50),
  ('{CANCELLED}', '{CHIPS}', 'Masala Chips', 'pc', 20.00, 20.00, 1.000, 20.00),
  ('{CANCELLED}', NULL, 'Old Biscuits', 'pc', 10.00, 10.00, 2.000, 20.00);
INSERT INTO legacy.payments (order_id, provider_order_id, amount, status, raw, created_at)
  VALUES
  ('{UNPAID}', 'order_OLD123', 129.50, 'created', '{{"id": "order_OLD123"}}',
   '2026-12-08T10:00:01Z'),
  ('{UNPAID}', NULL, 129.50, 'failed', NULL, '2026-12-08T10:00:02Z');
INSERT INTO legacy.staff_notifications (kind, order_id, title, body, created_at, read_at)
  VALUES
  ('new_order', '{DONE}', 'New order #1001', 'Delivery, COD', '2026-11-29T08:00:00Z',
   '2026-11-29T08:05:00Z'),
  ('cancelled', '{CANCELLED}', 'Order #1003 cancelled', NULL, '2026-12-08T11:30:00Z', NULL);
INSERT INTO legacy.device_tokens (token, user_id, app, platform) VALUES
  ('fcm-asha', '{ASHA}', 'customer', 'android'),
  ('fcm-owner-dashboard', '{OWNER}', 'dashboard', 'android');
"""  # noqa: S608 - fixed test data


@pytest.fixture
def db_session(owner_session: AsyncSession) -> AsyncSession:
    """The import is an operator command: it runs as the schema's owner and
    reads the old system's schemas, which the API's role cannot."""
    return owner_session


async def build_old_system(session: AsyncSession, data: str = OLD_DATA) -> None:
    for script in (OLD_SCHEMA, data):
        for statement in script.split(";\n"):
            if statement.strip():
                await session.execute(text(statement))


async def fake_fetch(url: str) -> bytes:
    if url not in IMAGES:
        raise httpx.HTTPError("404 Not Found")
    return IMAGES[url]


async def new_store(session: AsyncSession, owner: UUID = OWNER) -> tenancy_service.CreatedTenant:
    """The cut-over creates the tenant first, with the old owner's Supabase id."""
    return await tenancy_service.create_tenant_with_owner(
        session, name="SAT MART", slug="sat-mart", owner_auth_subject=str(owner)
    )


@pytest.fixture
async def imported(
    db_session: AsyncSession, media: FakeMediaStorage
) -> tuple[tenancy_service.CreatedTenant, ImportReport]:
    await build_old_system(db_session)
    created = await new_store(db_session)
    report = await import_legacy(
        db_session,
        store_id=created.store_id,
        source_schema="legacy",
        auth_schema="legacy_auth",
        fetch=fake_fetch,
        image_url_prefix=OLD_BUCKET,
        storage=media,
    )
    db_session.expire_all()
    return created, report


async def user_id(session: AsyncSession, subject: UUID) -> UUID:
    found = await session.scalar(select(User.id).where(User.auth_subject == str(subject)))
    assert found is not None
    return found


# --- what gets copied --------------------------------------------------------


async def test_the_report_counts_everything(
    imported: tuple[tenancy_service.CreatedTenant, ImportReport],
) -> None:
    _, report = imported
    assert report.imported == {
        "users": 5,
        "staff memberships": 2,  # the owner is already a member from create-tenant
        "store settings": 1,
        "categories": 2,
        "items": 3,
        "items for deleted lines": 1,
        "banners": 1,
        "addresses": 2,
        "orders": 3,
        "order lines": 5,
        "order history entries": 3,
        "payments": 1,
        "staff notices": 2,
        "customer device tokens": 1,
    }
    assert report.skipped == {
        "banners without image": 1,
        "payments never sent": 1,
        "dashboard device tokens": 1,
    }
    assert (report.images_found, report.images_copied) == (4, 3)
    assert len(report.image_failures) == 1
    assert "banner2.jpg" in report.image_failures[0]


async def test_users_keep_their_login_and_staff_their_roles(
    db_session: AsyncSession, imported: tuple[tenancy_service.CreatedTenant, ImportReport]
) -> None:
    created, _ = imported
    users = {
        u.auth_subject: u
        for u in await db_session.scalars(
            select(User).where(User.auth_subject.in_([str(x) for x in (OWNER, ASHA, RAVI)]))
        )
    }
    # The owner row from create-tenant is the same user, now with the old name and email.
    assert users[str(OWNER)].id == created.owner_user_id
    assert users[str(OWNER)].full_name == "Shop Owner"
    assert users[str(OWNER)].email == "owner@satmart.test"
    assert users[str(ASHA)].phone == "919800000004"
    # No profile: the Supabase user's phone is used, and an empty email is no email.
    assert (users[str(RAVI)].phone, users[str(RAVI)].email) == ("919800000005", None)

    roles = {
        m.user_id: m.role
        for m in await db_session.scalars(
            select(Membership).where(Membership.store_id == created.store_id)
        )
    }
    assert roles == {
        created.owner_user_id: "owner",
        await user_id(db_session, STAFF): "staff",
        await user_id(db_session, RIDER): "delivery",
    }


async def test_store_settings_are_in_paise(
    db_session: AsyncSession, imported: tuple[tenancy_service.CreatedTenant, ImportReport]
) -> None:
    created, _ = imported
    store = await db_session.get(Store, created.store_id)
    settings = await db_session.get(StoreSettings, created.store_id)
    assert store is not None and settings is not None
    assert store.name == "SAT MART Ahmedabad"
    assert (settings.delivery_fee_paise, settings.free_delivery_above_paise) == (2550, 49900)
    assert settings.min_order_paise == 9900
    assert settings.delivery_pincodes == ["380001", "380002"]
    assert settings.cod_enabled is False
    assert (settings.phone, settings.address) == ("9800000000", "Main Road")


async def test_catalogue_is_copied_with_images(
    db_session: AsyncSession,
    media: FakeMediaStorage,
    imported: tuple[tenancy_service.CreatedTenant, ImportReport],
) -> None:
    created, _ = imported
    prefix = f"{created.tenant_id}/{created.store_id}/"
    items = {
        i.name: i
        for i in await db_session.scalars(select(Item).where(Item.store_id == created.store_id))
    }
    rice = items["Basmati Rice 1kg"]
    assert (rice.price_paise, rice.mrp_paise, rice.stock) == (12950, 15000, Decimal("40.000"))
    assert (rice.source, rice.external_id, rice.is_featured) == ("sync", "TOC-1", True)
    assert rice.image_path is not None and rice.image_path.startswith(prefix)
    assert media.saved[rice.image_path] == (JPEG, "image/jpeg")
    assert items["Neem Soap"].source == "manual"
    assert items["Neem Soap"].image_path is None

    grocery = await db_session.scalar(select(Category).where(Category.external_id == "G1"))
    assert grocery is not None and rice.category_id == grocery.id
    assert grocery.image_path is not None and grocery.image_path.endswith(".png")

    banner = await db_session.scalar(select(Banner).where(Banner.store_id == created.store_id))
    assert banner is not None
    assert (banner.title, banner.category_id) == ("Diwali offers", grocery.id)

    # Order lines whose item was deleted point to one hidden item per name.
    gone = items["Old Biscuits"]
    assert (gone.is_active, gone.discontinued, gone.external_id) == (False, True, None)


async def test_orders_keep_numbers_money_and_history(
    db_session: AsyncSession, imported: tuple[tenancy_service.CreatedTenant, ImportReport]
) -> None:
    created, _ = imported
    orders = {
        o.order_no: o
        for o in await db_session.scalars(select(Order).where(Order.store_id == created.store_id))
    }
    done = orders[1001]
    assert (done.status, done.payment_status) == ("completed", "paid")
    assert (done.subtotal_paise, done.delivery_fee_paise, done.total_paise) == (29900, 2550, 32450)
    assert done.user_id == await user_id(db_session, ASHA)
    # The snapshot has only the fields the new API writes.
    assert done.address == {
        "label": "Home",
        "recipient_name": "Asha",
        "phone": "9800000004",
        "line1": "12 Lake View",
        "line2": None,
        "landmark": None,
        "city": "Ahmedabad",
        "state": None,
        "pincode": "380001",
    }
    assert done.stock_reserved is False
    assert done.payment_expires_at is None

    unpaid = orders[1002]
    assert unpaid.payment_expires_at is not None
    assert (unpaid.payment_expires_at - unpaid.created_at).total_seconds() == 15 * 60

    lines = list(await db_session.scalars(select(OrderItem).where(OrderItem.order_id == done.id)))
    assert sorted((line.name, line.qty, line.line_total_paise) for line in lines) == [
        ("Basmati Rice 1kg", Decimal("2.000"), 25900),
        ("Old Biscuits", Decimal("4.000"), 4000),
    ]
    events = list(
        await db_session.scalars(select(OrderEvent).where(OrderEvent.order_id == done.id))
    )
    assert [(e.from_status, e.to_status, e.actor) for e in events] == [
        (None, "completed", "system")
    ]

    # New orders carry on after the last old number.
    counter = await db_session.get(OrderCounter, created.store_id)
    assert counter is not None and counter.last_number == 1003


async def test_new_ids_sort_like_the_old_creation_times(
    db_session: AsyncSession, imported: tuple[tenancy_service.CreatedTenant, ImportReport]
) -> None:
    created, _ = imported
    by_id = list(
        await db_session.scalars(
            select(Order.order_no).where(Order.store_id == created.store_id).order_by(Order.id)
        )
    )
    assert by_id == [1001, 1002, 1003]
    first = await db_session.scalar(select(Order).where(Order.order_no == 1001))
    assert first is not None and first.id.version == 7


async def test_payments_notices_and_tokens(
    db_session: AsyncSession, imported: tuple[tenancy_service.CreatedTenant, ImportReport]
) -> None:
    created, _ = imported
    payment = await db_session.scalar(select(Payment).where(Payment.store_id == created.store_id))
    assert payment is not None
    assert (payment.provider_order_id, payment.amount_paise) == ("order_OLD123", 12950)
    assert payment.raw == {"id": "order_OLD123"}

    notices = list(
        await db_session.scalars(
            select(StaffNotice)
            .where(StaffNotice.store_id == created.store_id)
            .order_by(StaffNotice.id)
        )
    )
    assert [(n.kind, n.read_at is not None) for n in notices] == [
        ("new_order", True),
        ("cancelled", False),
    ]
    tokens = list(await db_session.scalars(select(DeviceToken.token)))
    assert "fcm-asha" in tokens and "fcm-owner-dashboard" not in tokens


async def test_customers_and_staff_see_imported_data_in_the_api(
    api: AsyncClient,
    db_session: AsyncSession,
    imported: tuple[tenancy_service.CreatedTenant, ImportReport],
) -> None:
    created, _ = imported
    mine = await api.get("/v1/orders", headers=as_user(str(ASHA)))
    assert mine.status_code == 200
    assert [o["order_no"] for o in mine.json()["items"]] == [1002, 1001]

    addresses = await api.get("/v1/me/addresses", headers=as_user(str(ASHA)))
    assert [a["label"] for a in addresses.json()] == ["Home", "Work"]

    staff = await api.get(
        f"/v1/admin/stores/{created.store_id}/orders", headers=as_user(str(STAFF))
    )
    assert staff.status_code == 200
    # Staff never see online orders that are still waiting for payment.
    assert {o["order_no"] for o in staff.json()["items"]} == {1001, 1003}


# --- refusals ----------------------------------------------------------------


async def test_dry_run_checks_images_without_saving(
    db_session: AsyncSession, media: FakeMediaStorage
) -> None:
    await build_old_system(db_session)
    created = await new_store(db_session)
    report = await import_legacy(
        db_session,
        store_id=created.store_id,
        source_schema="legacy",
        auth_schema="legacy_auth",
        fetch=fake_fetch,
        image_url_prefix=OLD_BUCKET,
        storage=None,
    )
    assert report.images_copied == 3
    assert media.saved == {}


async def test_without_images_banners_are_left_out(db_session: AsyncSession) -> None:
    await build_old_system(db_session)
    created = await new_store(db_session)
    report = await import_legacy(
        db_session, store_id=created.store_id, source_schema="legacy", auth_schema="legacy_auth"
    )
    assert (report.images_found, report.images_copied) == (4, 0)
    assert report.imported["banners"] == 0
    assert report.skipped["banners without image"] == 2


async def test_a_store_that_has_data_is_refused(
    db_session: AsyncSession, imported: tuple[tenancy_service.CreatedTenant, ImportReport]
) -> None:
    created, _ = imported
    with pytest.raises(ImportRefused, match="already has categories"):
        await import_legacy(
            db_session,
            store_id=created.store_id,
            source_schema="legacy",
            auth_schema="legacy_auth",
        )


async def test_data_that_does_not_fit_is_refused_before_writing(
    db_session: AsyncSession,
) -> None:
    await build_old_system(db_session)
    await db_session.execute(text("UPDATE legacy.orders SET total = 999 WHERE order_no = 1002"))
    await db_session.execute(
        text("UPDATE legacy.addresses SET pincode = '3800010000000' WHERE label = 'Work'")
    )
    created = await new_store(db_session)
    with pytest.raises(ImportRefused) as refused:
        await import_legacy(
            db_session,
            store_id=created.store_id,
            source_schema="legacy",
            auth_schema="legacy_auth",
        )
    assert refused.value.problems == [
        "1 addresses.pincode longer than 10 characters",
        "Orders whose total is not subtotal + delivery fee: 1002",
    ]
    assert (
        await db_session.scalar(select(Order.id).where(Order.store_id == created.store_id)) is None
    )


async def test_missing_old_tables_are_named(db_session: AsyncSession) -> None:
    created = await new_store(db_session)
    with pytest.raises(ImportRefused) as refused:
        await import_legacy(db_session, store_id=created.store_id, source_schema="nothing_here")
    assert "Old table not found: nothing_here.profiles" in refused.value.problems


async def test_schema_names_are_checked(db_session: AsyncSession) -> None:
    created = await new_store(db_session)
    with pytest.raises(ImportRefused, match="Not a schema name"):
        await import_legacy(db_session, store_id=created.store_id, source_schema='x"; drop')


async def test_only_images_in_the_old_bucket_are_downloaded(db_session: AsyncSession) -> None:
    await build_old_system(db_session)
    await db_session.execute(
        text(
            "UPDATE legacy.items SET image_url = 'http://169.254.169.254/computeMetadata/v1/' "
            "WHERE name = 'Neem Soap'"
        )
    )
    await db_session.execute(
        text(
            f"UPDATE legacy.items SET image_url = '{OLD_BUCKET}../private/x.jpg' "  # noqa: S608
            "WHERE name = 'Masala Chips'"
        )
    )
    asked: list[str] = []

    async def recording_fetch(url: str) -> bytes:
        asked.append(url)
        return await fake_fetch(url)

    created = await new_store(db_session)
    report = await import_legacy(
        db_session,
        store_id=created.store_id,
        source_schema="legacy",
        auth_schema="legacy_auth",
        fetch=recording_fetch,
        image_url_prefix=OLD_BUCKET,
    )
    assert all(url.startswith(OLD_BUCKET) and ".." not in url for url in asked)
    refused = [f for f in report.image_failures if "not in the old image bucket" in f]
    assert len(refused) == 2


async def test_images_need_the_old_bucket_address(db_session: AsyncSession) -> None:
    await build_old_system(db_session)
    created = await new_store(db_session)
    for prefix in (None, "http://old.test/", "https://old.test/no-slash"):
        with pytest.raises(ImportRefused, match="old bucket"):
            await import_legacy(
                db_session,
                store_id=created.store_id,
                source_schema="legacy",
                auth_schema="legacy_auth",
                fetch=fake_fetch,
                image_url_prefix=prefix,
            )


async def test_the_report_names_everyone_who_becomes_staff(
    imported: tuple[tenancy_service.CreatedTenant, ImportReport],
) -> None:
    _, report = imported
    assert report.staff == [
        f"delivery Rider  ({RIDER})",
        f"owner    Shop Owner  ({OWNER})",
        f"staff    Counter Staff  ({STAFF})",
    ]
    assert f"member: owner    Shop Owner  ({OWNER})" in report.lines()
