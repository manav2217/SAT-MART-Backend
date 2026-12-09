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
| Browse a shop | `GET /v1/stores/{store_id}/categories`, `/items` (`q`, `category_id`, `featured`, `ids`, `sort=name\|price_asc\|price_desc`), `/items/count`, `/items/{id}`, `/banners` | Anyone, no login |
| Manage the catalogue | `/v1/admin/stores/{store_id}/categories`, `/items`, `/banners`, `/images` | Owner, manager, staff |
| Store and checkout rules | `GET /v1/stores/{store_id}` | Anyone, no login |
| Address book | `/v1/me/addresses` | The signed-in customer |
| Place an order | `POST /v1/stores/{store_id}/orders` | The signed-in customer |
| My orders | `GET /v1/orders`, `/orders/{id}`, `POST /orders/{id}/cancel` | The signed-in customer |
| Pay online | `POST /v1/orders/{id}/payment`, `/payment/verify` | The signed-in customer |
| Store settings | `/v1/admin/stores/{store_id}/settings` | Read: all staff. Change: owner, manager |
| Run the shop's orders | `/v1/admin/stores/{store_id}/orders`, `/orders/{id}`, `/orders/{id}/status`, `/payment-received` | Owner, manager, staff |
| Record a refund | `POST /v1/admin/stores/{store_id}/orders/{id}/refunded` | Owner, manager |
| Delivery screen | `/v1/admin/stores/{store_id}/deliveries`, `POST /deliveries/{order_id}` | All staff, delivery included |
| Overview numbers | `GET /v1/admin/stores/{store_id}/stats` | Owner, manager, staff |
| Dashboard notifications | `/v1/admin/stores/{store_id}/notifications`, `/notifications/read` | Owner, manager, staff |
| Staff | `/v1/admin/stores/{store_id}/members`, `/members/{user_id}`, `/invitations` | Read: owner, manager. Change: owner |
| Join a store | `GET /v1/me/invitations`, `POST /v1/me/invitations/{id}/accept` | The invited person |
| My name | `PATCH /v1/me` | Any signed-in user |
| Push notifications on this device | `PUT /v1/me/devices`, `POST /v1/me/devices/unregister` | Any signed-in user |
| Report an app error | `POST /v1/app-errors` | Anyone, login optional |
| Read app errors | `GET /v1/admin/stores/{store_id}/app-errors` | Owner |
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
- **Search** (`q`) matches part of a name or a whole barcode. Part-of-name
  search uses a trigram index (`pg_trgm`, in the `extensions` schema).
- **Caching:** what shoppers browse (the "Anyone, no login" rows above) is sent
  with `Cache-Control: public, max-age=30`, so a CDN or browser may show stock
  and prices up to 30 seconds late. Placing an order always checks them afresh.
- **Request size:** a body over 1 MB is refused with `413 request.too_large`
  before it is read. Image uploads may be 5 MB, sync batches 4 MB.
- **Errors** all have the same shape (see "Error codes" below).

## Orders and payments

**Placing an order.** The client sends item ids and quantities, never prices.
The API works out prices, the delivery fee and the total from its own data,
and refuses with a `code` the app can show (`order.out_of_stock`,
`order.below_minimum`, `store.closed`, …). `expected_total_paise` is optional:
send the total the customer saw, and the order is refused if it no longer
matches.

**Limits against abuse.** Per customer and per store:

| Limit | Refused with |
|---|---|
| 5 orders in 10 minutes | `429 order.too_many` |
| 3 cash orders open at once (not yet completed or cancelled). Cash orders hold stock with no time limit, so this stops a few accounts from making the shop "out of stock" | `409 order.too_many_open` |
| 50 of one item per order (pieces, kg or litres; two cart lines of the same item count together) | `409 order.qty_limit` |
| 100 lines per cart | `422 request.invalid` |

A customer's orders at one store are placed one after the other (a database
lock), so parallel requests cannot slip past these limits. The numbers are
constants at the top of `app/modules/orders/service.py`.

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

**Scheduled jobs.** A scheduler calls these. In production it is Cloud
Scheduler, signing each call with a Google ID token for its service account
(`TASKS_SERVICE_ACCOUNT`, `TASKS_AUDIENCE`); elsewhere the `TASKS_TOKEN` is
sent as a bearer token:

| Path | How often | What it does |
|---|---|---|
| `/internal/tasks/expire-orders` | every few minutes | Cancels unpaid online orders that ran out of time |
| `/internal/tasks/deliver-notifications` | every minute | Sends queued push notifications, retries failed ones |
| `/internal/tasks/cleanup` | once a day | Deletes app error reports older than 30 days and delivered notifications older than 7 |

```bash
curl -X POST -H "Authorization: Bearer $TASKS_TOKEN" https://YOUR-API-ADDRESS/internal/tasks/expire-orders
```

`uv run python -m app.cli expire-orders` does the first from a terminal.

**Razorpay webhook setup.** In Razorpay's dashboard add the webhook
`https://YOUR-API-ADDRESS/v1/webhooks/razorpay` with the events
`payment.captured`, `payment.failed` and `order.paid`, and put the same secret
in `RAZORPAY_WEBHOOK_SECRET`.

## Running the shop

**Orders.** Staff move an order one step at a time with
`POST …/orders/{id}/status` (`{"status": "confirmed"}`), or cancel it with an
optional `note`. Asking for the status an order already has changes nothing,
so a double tap is harmless. An order still waiting for an online payment
cannot be moved on by staff, only cancelled; it is left out of the order list
unless `status=pending_payment` is asked for.

**Money.** Completing a cash order does not mark it paid:
`POST …/payment-received` (or the delivery person's `cash_received`) does.
Cancelling a paid order sets `payment_status` to `refund_pending`. The refund
itself is made by hand in Razorpay's dashboard or in cash; an owner or manager
then records it with `POST …/refunded`. These show in the order's `history`
as entries whose `from_status` and `to_status` are equal.

**Delivery staff** see only home-delivery orders that are packed, on their
way, or delivered in the last 24 hours, and have three actions on them:
`out_for_delivery`, `delivered`, `cash_received`. Each is safe to send twice.

**Staff.** The API never creates logins or handles passwords. The owner
invites an email address with a role; that person signs in to the dashboard
with that address, sees the invitation and accepts it. No email is sent by
the API: the owner tells them. This relies on the identity provider only
putting a *confirmed* email address into its tokens (Supabase: keep "Confirm
email" switched on). Nobody can change or remove their own access, and a
store always keeps at least one owner.

**Overview numbers** (`…/stats`) use the store's own timezone for "today" and
the last seven days. Cancelled orders and online orders that were never paid
are not counted. Low stock means `stock - reserved` at or below `low_stock_at`
(default 5).

**App error reports.** The apps post unexpected errors to `/v1/app-errors`.
It always answers 204. Reports are limited to 30 per person and 60 per
network address in ten minutes (more are dropped), cut to 2,000 characters,
and deleted after 30 days. The sender's address is not stored, only a keyed
fingerprint of it. An owner sees reports sent with their store's id.

## Notifications

When an order changes, two things are written in the same database
transaction as the change, so they exist exactly when the change does:

- a line in the store's notification list (`…/notifications`) for a new
  order, a cancellation by the customer, and a refund that is due. The
  dashboard reads this list; it does not depend on push working;
- a row in `outbox_events`, the queue of push notifications to send.

Sending happens afterwards: straight after the request when push is set up
(best effort), and by the `deliver-notifications` job, which is what
guarantees it. A failed send is retried after 1, 2, 4, 8 and 16 minutes and
then given up on. A device Firebase reports as gone is forgotten.

| Change | Customer | Owner, manager, staff | Delivery staff |
|---|---|---|---|
| Order placed (cash), or paid (online) | | New order | |
| Confirmed, ready for pickup, out for delivery, completed | Told | | |
| Packed | Told | | Told, for home delivery |
| Cancelled by the customer | | Told | |
| Cancelled by the store or unpaid in time | Told | | |
| Paid order cancelled | | Refund needed | |

The wording is in `app/modules/notifications/messages.py`.

**Devices.** An app calls `PUT /v1/me/devices` with its Firebase token (or
installation id) after sign-in and whenever the token changes, and
`POST /v1/me/devices/unregister` on sign-out. A token belongs to whoever
registered it last. Only staff can register a device for the dashboard.

**Not here:** login text messages (OTP) are sent by the identity provider,
not by this API.

## Sync agent

`agent/` runs on the shop's PC next to its billing software (Turnover Center).
It reads items, cleans them, and uploads them through `/v1/agent/…`. It holds
one secret: an agent key, which can only upload items for its own store.

A sync run: start a run, send items in batches of 500, complete the run. The
API then hides synced items the run did not send. Sending a batch twice is
harmless, so the agent retries after network errors. A run that sends nothing
hides nothing.

Safeguards against a bad read or a stolen key:

- **Half the catalogue missing:** if a run misses more than half of the synced
  items on sale (and more than 25 of them), nothing is hidden and the run's
  message says why.
- **Mass repricing:** a batch that would change the price of more than half of
  its known items (and more than 25 of them) by more than 50%, up or down, is
  refused (`409 sync.mass_repricing`). The run shows as failed on the Sync
  screen with the counts. Usually the price column is mapped wrongly in
  `config.json`. If the new prices really are right, change them in the
  dashboard first; the next sync then goes through. Ordinary changes (all
  prices up 18% for GST, a few items halved) are not affected.
- **Plain http:** the agent refuses an `api_url` that is not `https://`,
  except `http://localhost` for trying it against a local API.
- **The config file:** `windows\setup_sync.ps1` lets only the Windows user it
  runs as (plus SYSTEM and administrators) read `config.json`, which holds the
  agent key and the SQL Server password.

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
  `app/core/errors.py` and "Error codes" below.

## Error codes

Every error answers `application/problem+json`:

```json
{"type": "about:blank", "status": 409, "code": "order.out_of_stock",
 "title": "Tata Salt is out of stock", "item_id": "…", "request_id": "…"}
```

`title` is written to be shown to the person as it is. `code` is stable: apps
decide what to do by it, never by the title. Some codes carry extra fields
(listed below). `request_id` matches the API's log line for the request.

| Code | Status | When | Extra fields |
|---|---|---|---|
| `auth.invalid_token` | 401 | Missing, expired or wrong login token | |
| `auth.forbidden` | 403 | The role does not allow this | |
| `<thing>.not_found` | 404 | No such store, item, order, … (also for one the caller may not see) | |
| `request.invalid` | 422 | A field is missing or wrong | `errors: [{field, message}]` |
| `request.too_large` | 413 | Body over the size limit | |
| `request.invalid_cursor` | 422 | A page cursor that was not given by the API | |
| `server.error` | 500 | A bug or an outage; details only in the logs | |
| **Placing an order** | | | |
| `store.closed` | 409 | The store is not taking orders | |
| `order.delivery_unavailable`, `order.pickup_unavailable` | 409 | That way of getting the order is off | |
| `order.cod_unavailable`, `order.online_unavailable` | 409 | That way of paying is off | |
| `order.address_required` | 422 | Delivery without an address | |
| `order.pincode_not_served` | 409 | The store does not deliver there | `pincode` |
| `order.item_unavailable` | 409 | Item hidden, discontinued or without a price | `item_id` |
| `order.out_of_stock` | 409 | None left | `item_id` |
| `order.insufficient_stock` | 409 | Fewer left than asked for | `item_id`, `available` |
| `order.qty_limit` | 409 | More than 50 of one item | `item_id`, `max_qty` |
| `order.below_minimum` | 409 | Below the store's minimum order | `min_order_paise` |
| `order.price_changed` | 409 | Total differs from `expected_total_paise`: refresh the cart | `total_paise` |
| `order.too_many` | 429 | More than 5 orders in 10 minutes | |
| `order.too_many_open` | 409 | Already 3 open cash orders | `max_open` |
| `order.idempotency_key_reused` | 409 | Same `Idempotency-Key`, different order | |
| `request.invalid_idempotency_key` | 422 | Missing or malformed `Idempotency-Key` | |
| **After the order** | | | |
| `order.already_in_progress` | 409 | Customer cancelling after the store started | |
| `order.invalid_transition` | 409 | Staff moving an order to a status it cannot reach | |
| `order.awaiting_payment`, `order.already_paid`, `order.not_cash`, `order.not_out_yet`, `order.no_payment_due`, `order.no_refund_due` | 409 | Staff actions that do not fit the order's state | |
| **Paying online** | | | |
| `payment.not_configured` | 503 | Razorpay is not set up | |
| `payment.provider_unavailable` | 502 | Razorpay could not be reached: try again | |
| `payment.not_online`, `payment.already_paid`, `payment.order_closed`, `payment.window_closed` | 409 | The order cannot be paid now | |
| `payment.verification_failed`, `payment.mismatch` | 422 | The checkout result is not genuine or not for this order | |
| **Staff and stores** | | | |
| `invitation.wrong_code` | 422 | Accepting with the wrong code | |
| `invitation.too_many`, `address.too_many`, `agent_key.too_many` | 409 | Too many waiting invitations, saved addresses or agent keys | |
| `member.exists`, `member.last_owner`, `member.cannot_change_self` | 409 | Staff changes that are not allowed | |
| `tenant.invalid_slug`, `tenant.slug_taken` | 422, 409 | Creating a business (operator command) | |
| **Catalogue and images** | | | |
| `item.managed_by_sync` | 409 | Changing a field the billing software owns | |
| `category.unknown` | 422 | A category of another store, or none | |
| `image.too_large`, `image.unsupported_type`, `image.invalid_path` | 413, 415, 422 | Bad upload or image path | |
| `image.storage_unavailable` | 502 | Storage could not be reached: try again | |
| **Sync agent** | | | |
| `auth.invalid_agent_key` | 401 | Wrong or revoked key, or the store is closed | |
| `sync_run.not_running` | 409 | Sending to a run that has ended | |
| `sync.mass_repricing` | 409 | See "Sync agent" | `repriced`, `known` |

## Configuration

Every setting is an environment variable. No secret is ever committed. For
running outside Docker, put them in `api/.env` (ignored by git).

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `DATABASE_URL` | yes | | SQLAlchemy URL, `postgresql+asyncpg://user:password@host:port/dbname`. Local: `postgresql+asyncpg://satmart:satmart@localhost:5433/satmart`. Production: Supabase's "Session pooler" connection string with the scheme changed to `postgresql+asyncpg://`, stored as a secret on the host |
| `ENVIRONMENT` | on Cloud Run | `local` | `local`, `test` or `production`. On Cloud Run anything but `production` is refused, and `production` refuses to start without safe login settings: `AUTH_ISSUER`, `AUTH_JWKS_URL` or a non-development `AUTH_JWT_SECRET` of 32+ characters, the scheduler's `TASKS_SERVICE_ACCOUNT` and `TASKS_AUDIENCE` (or a `TASKS_TOKEN` of 32+ characters), and a `FINGERPRINT_SECRET` of 32+ characters |
| `LOG_LEVEL` | no | `INFO` | |
| `APP_VERSION` | no | `dev` | Set by the deploy pipeline |
| `DB_POOL_SIZE` | no | `5` | Database connections kept open per API instance |
| `DB_MAX_OVERFLOW` | no | `10` | Extra connections per instance under load. Keep instances × (pool + overflow) below the database pooler's limit |
| `AUTH_JWKS_URL` | one of these two | | Where the identity provider publishes its public keys. Supabase: `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json` |
| `AUTH_JWT_SECRET` | one of these two | | For a provider that signs tokens with a shared secret instead. Store as a secret |
| `AUTH_ISSUER` | in production | | Expected token issuer. Supabase: `https://<project-ref>.supabase.co/auth/v1` |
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
| `FCM_SERVICE_ACCOUNT` | for push notifications | | The Firebase service account's JSON, as text. Without it nothing is pushed; the dashboard's notification list still works. Store as a secret |
| `DASHBOARD_URL` | no | | Opened when a staff member clicks a browser notification; also the start of staff invite links |
| `CORS_ORIGINS` | for the web dashboard | | Addresses of the web pages that may call the API from a browser, comma-separated, e.g. `https://dashboard.example.in`. Exact addresses only; `*` is refused. Phone apps do not need it |
| `TRUSTED_PROXY_HOPS` | on Cloud Run | `0` | How many proxies in front of the API append the caller's address to `X-Forwarded-For`; the address is read that many entries from the right. Cloud Run: `1`. `0` uses the connection's own address |
| `TASKS_SERVICE_ACCOUNT` | in production | | Email of the service account Cloud Scheduler signs its calls as. With `TASKS_AUDIENCE`, only Google ID tokens for that account may call `/internal/tasks/…` |
| `TASKS_AUDIENCE` | with the above | | The API's own `https://` address, which the scheduler's tokens are made for |
| `TASKS_TOKEN` | if no OIDC | | A shared bearer token for `/internal/tasks/…`, for development or a scheduler without OIDC. With neither, those endpoints answer 404. Store as a secret |
| `FINGERPRINT_SECRET` | in production | | Key for the one-way fingerprints of callers' addresses that limit anonymous error reports. 32+ characters. Store as a secret |

## Hosting

- API: Google Cloud Run (Mumbai), from the image built by `api/Dockerfile`.
- Database: Supabase PostgreSQL. All tables live in the `app` schema, which
  Supabase's own data API does not expose; the API connects as `satmart_api`.
- Images: a public Supabase Storage bucket.

Setup and how deploys work: [deploy/README.md](deploy/README.md).
Everything to do by hand before launch, in order: [deploy/GO-LIVE.md](deploy/GO-LIVE.md).
Backups and alerts: [deploy/README.md, steps 11 and 12](deploy/README.md#11-backups).
