# SAT MART backend

The API that owns all data and business rules. The mobile app, the web
dashboard and the shop-PC sync agent only talk to this API.

Design: `../docs/13-target-architecture.md`. Plan: `../docs/14-phase-1-plan.md`.

## Layout

```
api/
  app/
    core/        settings, database, logging, request middleware
    modules/     one folder per feature area: health, identity, tenancy,
                 catalogue, media, sync, addresses, orders, payments, tasks
    cli.py       operator commands (onboarding a tenant, creating an agent
                 key, expiring unpaid orders)
    main.py      application entry point
  migrations/    Alembic migrations (the only way the schema changes)
  tests/
agent/           sync agent for shop PCs; see "Sync agent" below
```

Inside a module: `router` (HTTP) → `service` (rules, transactions,
permissions) → `repository` (SQL). A module never reads another module's
tables directly.

## Run locally

Needs Docker.

```bash
docker compose up --build
```

Then open http://localhost:8000/healthz and http://localhost:8000/docs.

## Develop

Needs [uv](https://docs.astral.sh/uv/). Run these from `api/`.

| Task | Command |
|---|---|
| Install dependencies | `uv sync` |
| Tests | `uv run pytest` |
| Lint | `uv run ruff check .` |
| Format | `uv run ruff format .` |
| Type-check | `uv run pyright` |
| New migration | `uv run alembic revision --autogenerate -m "what changed"` |
| Apply migrations | `uv run alembic upgrade head` |

## Tests

Tests that touch the database use a real PostgreSQL. Start the local one
first, from `backend/`:

```bash
docker compose up -d db
```

They run in a separate database, `satmart_test`, which is created
automatically and rebuilt from the migrations on every run. Each test is
rolled back, so tests never see each other's rows. The test setup refuses to
run against any database whose name does not end in `_test`.

## Onboarding a shop

Until the platform console exists, a tenant is created from the command line.
The owner must already have an account with the identity provider; pass their
user id from there.

```bash
uv run python -m app.cli create-tenant --name "SAT MART" --slug sat-mart --owner-subject <user-id>
```

## What the API offers

The full, always current list is at http://localhost:8000/docs.

| Area | Paths | Who |
|---|---|---|
| Browse a shop | `GET /v1/stores/{store_id}/categories`, `/items`, `/items/{id}`, `/banners` | Anyone, no login |
| Manage the catalogue | `/v1/admin/stores/{store_id}/categories`, `/items`, `/banners`, `/images` | Owner, manager, staff |
| Store and checkout rules | `GET /v1/stores/{store_id}` | Anyone, no login |
| Address book | `/v1/me/addresses` | The signed-in customer |
| Place an order | `POST /v1/stores/{store_id}/orders` | The signed-in customer |
| My orders | `GET /v1/orders`, `/orders/{id}`, `POST /orders/{id}/cancel` | The signed-in customer |
| Pay online | `POST /v1/orders/{id}/payment`, `/payment/verify` | The signed-in customer |
| Store settings | `/v1/admin/stores/{store_id}/settings` | Read: all staff. Change: owner, manager |
| Sync history | `GET /v1/admin/stores/{store_id}/sync-runs` | Owner, manager, staff |
| Agent keys | `/v1/admin/stores/{store_id}/agent-keys` | Owner |
| Upload from billing software | `/v1/agent/…` | A sync agent, with its key |

Conventions:

- **Money** is whole paise (`price_paise: 2700` is ₹27.00). Stock and GST rate
  are decimal strings.
- **Lists of items** come in pages: pass the `next_cursor` of one response as
  `cursor` in the next. `null` means the last page.
- **Images** are uploaded first (`POST …/images`, the request body is the
  file), then the `path` that comes back is saved on an item, category or
  banner as `image_path`. Responses carry a ready-to-use `image_url`.
- **Synced items:** name, barcode, brand, unit, price, MRP, stock and GST of
  an item that came from the billing software cannot be changed here
  (`409 item.managed_by_sync`). Description, photo, category, featured and
  visibility can.
- **Search** (`q`) matches part of a name or a whole barcode. It scans the
  shop's items; a trigram index should be added before a shop has more than a
  few tens of thousands of items.

## Orders and payments

**Placing an order.** The client sends item ids and quantities, never prices.
The API works out prices, the delivery fee and the total from its own data,
and refuses with a `code` the app can show (`order.out_of_stock`,
`order.below_minimum`, `store.closed`, …). `expected_total_paise` is optional:
send the total the customer saw, and the order is refused if it no longer
matches.

**Retries.** `POST …/orders` needs an `Idempotency-Key` header: a new random
value per order. Sending the same request again with the same key returns the
order already made (status 200 instead of 201), never a second one.

**Stock.** `items.stock` is what the billing software reports and is only
changed by the sync. A placed order adds its quantities to `items.reserved`;
what customers can buy is `stock - reserved`. The hold is released when the
order is cancelled, runs out of time, or is completed (it is then billed in
the billing software, which lowers `stock` at the next sync).

**Statuses.**

```
pending_payment ─► placed ─► confirmed ─► packed ─┬─► out_for_delivery ─┐
                                                  └─► ready_for_pickup ─┴─► completed
```

Any status before `completed` can go to `cancelled`. The rules are in
`app/modules/orders/state.py`, and every change goes through
`orders.service.transition`, which also writes the order's history
(`order_events`). A customer can cancel until the store confirms the order.

**Paying online.** Place the order (status `pending_payment`), then call
`POST /orders/{id}/payment` for what the Razorpay checkout needs. Payment is
confirmed two ways, with the same result whichever comes first: the app posts
the checkout's signed result to `/payment/verify`, and Razorpay calls
`POST /v1/webhooks/razorpay`. Both are checked against a signature and the
order's amount.

**Unpaid orders.** An online order must be paid within the store's
`payment_window_minutes` (default 15). After that a scheduled job cancels it
and frees its stock. Money that arrives for a cancelled order does not bring
it back; the order's `payment_status` becomes `refund_pending` for staff to
refund.

**The scheduled job.** Call this every few minutes (Cloud Scheduler in
production), with the `TASKS_TOKEN` as a bearer token:

```bash
curl -X POST -H "Authorization: Bearer $TASKS_TOKEN" https://YOUR-API-ADDRESS/internal/tasks/expire-orders
```

`uv run python -m app.cli expire-orders` does the same from a terminal.

**Razorpay webhook setup.** In Razorpay's dashboard add the webhook
`https://YOUR-API-ADDRESS/v1/webhooks/razorpay` with the events
`payment.captured`, `payment.failed` and `order.paid`, and put the same secret
in `RAZORPAY_WEBHOOK_SECRET`.

## Sync agent

`agent/` runs on the shop's PC next to its billing software (Turnover Center).
It reads items, cleans them, and uploads them through `/v1/agent/…`. It holds
one secret: an agent key, which can only upload items for its own store.

A sync run: start a run, send items in batches of 500, complete the run. The
API then hides synced items the run did not send. Sending a batch twice is
harmless, so the agent retries after network errors. A run that sends nothing
hides nothing.

Create the key (owners can also do this through the API):

```bash
uv run python -m app.cli create-agent-key --store-id <store-id> --name "Shop PC"
```

The key is shown once. On the shop PC, copy `agent/config.toc.example.json`
to `agent/config.json` and fill in `api_url`, `api_key` and the SQL Server
password; `config.json` is ignored by git. Then:

| Task | Command (from `agent/`) |
|---|---|
| Check the address and the key | `python sync.py --check` |
| See what would be uploaded | `python sync.py --dry-run` |
| One sync | `python sync.py --once` |
| Set up the 5-minute schedule (Windows) | `powershell -ExecutionPolicy Bypass -File windows\setup_sync.ps1` |
| Tests | `python -m unittest discover -s tests` |

## How requests are authorised

- **Who:** the API verifies the identity provider's access token on every
  request. It never sees passwords or one-time codes.
- **Which shop:** staff endpoints are under `/v1/admin/stores/{store_id}/…`.
  The store id is checked against the caller's memberships; a store the caller
  does not work at answers 404, the same as one that does not exist.
- **What:** each role has a fixed set of permissions, defined in
  `app/modules/tenancy/permissions.py`. Endpoints declare the permission they
  need with `require(Permission.…)`.
- **Customers' own data** (addresses, orders) is found by the signed-in user's
  id; another customer's order answers 404.
- **Sync agents** send an agent key instead of a login token. Only a hash of
  the key is stored. The key decides the store; an agent never names one.
- **Every query on shop data** takes a store scope (`StoreScope`) that only an
  authorisation check can produce, and filters on its tenant and store.
- **Errors** use one format (RFC 9457) with a stable `code` field; see
  `app/core/errors.py`.

## Configuration

Every setting is an environment variable. No secret is ever committed. For
running outside Docker, put them in `api/.env` (ignored by git).

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `DATABASE_URL` | yes | | SQLAlchemy URL, `postgresql+asyncpg://user:password@host:port/dbname`. Local: `postgresql+asyncpg://satmart:satmart@localhost:5433/satmart`. Production: Supabase's "Session pooler" connection string with the scheme changed to `postgresql+asyncpg://`, stored as a secret on the host |
| `ENVIRONMENT` | no | `local` | `local`, `test` or `production` |
| `LOG_LEVEL` | no | `INFO` | |
| `APP_VERSION` | no | `dev` | Set by the deploy pipeline |
| `DB_POOL_SIZE` | no | `5` | Database connections kept open per API instance |
| `AUTH_JWKS_URL` | one of these two | | Where the identity provider publishes its public keys. Supabase: `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json` |
| `AUTH_JWT_SECRET` | one of these two | | For a provider that signs tokens with a shared secret instead. Store as a secret |
| `AUTH_ISSUER` | recommended | | Expected token issuer. Supabase: `https://<project-ref>.supabase.co/auth/v1` |
| `AUTH_AUDIENCE` | no | `authenticated` | Expected token audience |
| `MEDIA_BACKEND` | in production | `local` | Where uploaded images go. `local`: a folder, served at `/media`, for development only and refused when `ENVIRONMENT=production`. `supabase`: a public Supabase Storage bucket |
| `MEDIA_LOCAL_DIR` | no | `.media` | Folder for `local` |
| `MEDIA_BUCKET` | no | `images` | Bucket for `supabase`. It must exist and be public |
| `SUPABASE_URL` | for `supabase` | | `https://<project-ref>.supabase.co` |
| `SUPABASE_SERVICE_KEY` | for `supabase` | | The project's secret key, used only to upload images. Store as a secret |
| `MEDIA_PUBLIC_BASE_URL` | no | from the backend | Address that image paths are appended to, e.g. a CDN in front of the bucket |
| `RAZORPAY_KEY_ID` | for online payments | | Without the key pair, shops can only take cash |
| `RAZORPAY_KEY_SECRET` | for online payments | | Store as a secret |
| `RAZORPAY_WEBHOOK_SECRET` | for online payments | | Signs Razorpay's webhook calls. Without it the webhook refuses everything. Store as a secret |
| `TASKS_TOKEN` | in production | | Lets the scheduler call `/internal/tasks/…`. Without it those endpoints answer 404. Store as a secret |

## Hosting

- API: Google Cloud Run (Mumbai), from the image built by `api/Dockerfile`.
- Database: the existing Supabase PostgreSQL. All tables live in the `app`
  schema, which Supabase's own data API does not expose.
- Images: a public Supabase Storage bucket.
