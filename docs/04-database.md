# 4. Database

## Basics

| Thing | Value |
|---|---|
| Database | PostgreSQL 17 on Supabase (Mumbai region) |
| Schema | **`app`** – every SAT MART table is here. Nothing is in `public` |
| How the API connects | Supabase **session pooler**, port 5432, `postgresql+asyncpg://...` |
| Code library | SQLAlchemy (async) |
| Schema changes | Only through **Alembic migrations** in `api/migrations/versions/` |
| Local database | Docker, `localhost:5433`, user/password/db all `satmart` |
| Test database | `satmart_test`, rebuilt from the migrations on every test run |

Do not use the transaction pooler (port 6543): it breaks prepared statements.
Do not use the direct address: Cloud Run cannot reach it (IPv6 only).

## Design rules used in every table

- **IDs are UUID v7.** They are unique everywhere and sorted by time, so "newest
  first" is just "biggest id first".
- **Money is in paise, as whole numbers** (`..._paise`, BigInteger). ₹12.50 is
  `1250`. No decimals, so no rounding mistakes.
- **Quantities are decimals** (`Numeric(12,3)`), because some items are sold by kg or litre.
- **Times are saved with time zone** (UTC inside the database).
- **`created_at` / `updated_at`** are set by the database itself.
- **One shop.** There are no tenant or store columns: the database holds one
  shop's data. Its settings are the single row of `shop_settings` (`id = 1`,
  enforced by a check), and order numbers come from the single row of
  `order_counters`.
- **Nothing important is deleted.** Items are hidden (`is_active`,
  `discontinued`), invitations are revoked, agent keys are revoked. Old orders
  keep pointing at real rows.
- **Orders copy what they need** (item name, price, MRP, address) at the time
  of the order. Later changes to items or addresses do not change old orders.
- **Checks inside the database** stop bad data even if code has a bug, e.g.
  price not negative, `total = subtotal + delivery fee`, quantity > 0,
  payment window 5–120 minutes.

## Tables

```mermaid
erDiagram
  users ||--o| memberships : "staff role"
  categories ||--o{ items : groups
  categories ||--o{ banners : "linked from"
  agent_keys ||--o{ sync_runs : made
  users ||--o{ addresses : has
  users ||--o{ orders : places
  orders ||--o{ order_items : contains
  items ||--o{ order_items : "is in"
  orders ||--o{ order_events : history
  orders ||--o{ payments : "paid by"
  orders ||--o{ refunds : "refunded by"
  users ||--o{ device_tokens : phones
```

### People and access

| Table | What it holds | Key points |
|---|---|---|
| `users` | One row per person who ever called the API | `auth_subject` = the Supabase user id (unique). Phone, email copied from the login token. No passwords here |
| `memberships` | Who is staff, with which role | At most one row per user (`user_id` unique) |
| `invitations` | Staff invites waiting to be accepted | Made to a mobile number (`+91` and ten digits). Only the hash of the code is saved. Expires after 14 days |
| `shop_settings` | Shop name, time zone (default `Asia/Kolkata`), opening hours, open/closed, delivery, fees, pincodes, payment window | Exactly one row, `id = 1` |

### Catalogue

| Table | What it holds | Key points |
|---|---|---|
| `categories` | Item groups | Can come from sync (`external_id`, unique) or be made by staff |
| `items` | Products | `stock` is set only by the sync. `reserved` = held by open orders. `source` = synced or manual. `external_id` = code in the billing software (unique) |
| `banners` | Images on the app home screen | Can link to a category |

Indexes on `items`: by name, by category, by barcode, and a
**trigram** index on the name for fast partial search.

### Sync

| Table | What it holds |
|---|---|
| `agent_keys` | Keys for the shop PC. Only a prefix and a SHA-256 hash are saved, never the key itself. Max 5 active at once |
| `sync_runs` | One row per sync: start, end, status, counts, message |

### Orders and payments

| Table | What it holds | Key points |
|---|---|---|
| `addresses` | Customer saved addresses | Max 20 per user |
| `orders` | Orders | Number unique. `(user, idempotency_key)` unique, so a repeated request cannot make two orders. `stock_reserved` says if stock is still held. `scheduled_for`: placed outside opening hours, the time the shop opens |
| `order_items` | Lines of an order | Copy of name, unit, price, MRP at order time |
| `order_events` | Every status change | From, to, who (customer / staff / system), when |
| `order_counters` | Last order number (one row) | Locked while a number is taken, so numbers never repeat |
| `payments` | Razorpay orders and payments | `provider_order_id` unique. `raw` keeps Razorpay's data for checking |
| `refunds` | Automatic Razorpay refunds | `provider_payment_id` unique: one refund per Razorpay payment, so money is never sent back twice. `status`: queued, sending, started, processed, failed, manual |

### Notifications and diagnostics

| Table | What it holds | Cleaned |
|---|---|---|
| `device_tokens` | Phone push tokens per user | When Firebase says a token is dead |
| `outbox_events` | Push messages waiting to be sent, with tries and last error | Sent ones after 7 days |
| `staff_notices` | Dashboard bell messages | – |
| `app_errors` | Errors reported by the apps | After 30 days |

## Two database logins (very important)

| Login | Used by | Can do |
|---|---|---|
| `postgres` (owner of schema `app`) | Migration job, admin command job | Everything, including changing tables |
| `satmart_api` | The live API | Read and write rows in `app`. **Cannot** change tables, cannot see other schemas |

The API checks its login at start. If it is the owner, a superuser, or can skip
row security, **it refuses to start**. So even if the API had a security bug,
it could not drop or change tables.

**Row-level security** is turned on for every table in `app`. Only
`satmart_api` has a rule that lets it see rows. Supabase's own roles (`anon`,
`authenticated`, `service_role`) have no rule, so even if someone turned on
Supabase's Data API for this schema, the public app keys would see nothing.

A new table **must** call `protect_table(...)` in its migration. A test
(`test_db_roles.py`) fails if you forget.

## Migrations

| File (in order) | What it added |
|---|---|
| `..._623748fe8601_tenants_stores_users_memberships` | users, tenants, stores, memberships |
| `..._e254f55a0666_catalogue_agent_keys_sync_runs` | categories, items, banners, agent keys, sync runs |
| `..._23460321360d_store_settings_addresses_orders_payments` | settings, addresses, orders, payments |
| `..._6823c685ffc6_invitations_notifications_app_errors` | invitations, devices, outbox, staff notices, app errors |
| `..._31c6ea22a998_invitation_codes` | invitation codes |
| `..._209e40e50bbb_api_role_and_row_security` | the `satmart_api` login and row-level security |
| `..._4f0b695fefab_item_name_trigram_index` | fast item name search |
| `..._75333a4c0408_single_shop` | one shop: moves the store's name, time zone and settings into `shop_settings`, drops every `tenant_id` / `store_id` and the `tenants`, `stores` and `store_settings` tables. Refuses to run if the database holds more than one store. Cannot be undone (restore a backup instead) |
| `..._8c1d2e3f4a5b_opening_hours` | opening hours (`shop_settings.opens_at`, `closes_at`, default 10:00 to 22:00) and `orders.scheduled_for`. Only adds columns |
| `..._9d2e3f4a5b6c_refunds` | `refunds`: automatic Razorpay refunds, one row per Razorpay payment. Only adds a table |
| `..._ae3f4a5b6c7d_invite_by_phone` | `invitations.email` becomes `invitations.phone`. Open email invitations are cancelled (invite those people again by number) |

How to make a change:

```bash
cd api
uv run alembic revision --autogenerate -m "what changed"
# read and fix the new file, then:
uv run alembic upgrade head
```

CI runs `alembic check`, which fails if the models and migrations do not match.
On deploy, the migration job runs **before** the new code. So: add first, use
later, remove last (see [page 1](01-deployment.md)). The single-shop migration
is the one exception to this rule
([details](../deploy/README.md#the-one-exception-the-single-shop-migration)).

## Backups

| What | Status |
|---|---|
| Supabase daily backups | **Not yet.** The Supabase organisation is on the Free plan, which has no daily backups. Upgrade to Pro **before launch** |
| Point-in-time recovery | Optional paid add-on. Worth it once real payments flow |
| Own copy outside Supabase | Monthly `pg_dump` of schema `app` (command in [../deploy/README.md](../deploy/README.md) step 11) |
| Images | Not in database backups. Items' photos can be uploaded again |
| Restore test | Not done yet. Do one into an empty project before launch |

The dump file holds customer phone numbers and addresses. Keep it private.
