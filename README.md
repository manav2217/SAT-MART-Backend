# SAT MART backend

The API that owns all data and business rules, and the sync agent that runs on
the shop PC. How it fits with the dashboard and the app:
[ARCHITECTURE.md](ARCHITECTURE.md).

API reference: Swagger at http://localhost:8000/docs (local and test only; it
is switched off in production).

## Run locally

Needs Docker, and a **test** Supabase project with phone sign-in (not the
production one). Sign-in works locally exactly as in production: mobile number
and SMS code. Supabase's test phone numbers (Authentication > Providers >
Phone) give a fixed code with no SMS sent.

Create a file named `.env` in this folder (it is never committed) with your
test project's address, from Supabase > Project Settings > API:

```
AUTH_JWKS_URL=https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
AUTH_ISSUER=https://<project-ref>.supabase.co/auth/v1
```

Both are public values. Then:

```bash
docker compose up --build
```

API on http://localhost:8000, database on `localhost:5433` (user, password and
database all `satmart`). Migrations run on start.

Sign in to the dashboard once with your number, copy your user id from
Supabase > Authentication > Users, and make yourself the owner (safe to run
again):

```bash
docker compose exec api python -m app.cli setup-shop --name "SAT MART" --owner-subject <your-user-id>
```

`docker-compose.test.yml` is only for the dashboard's automated browser tests,
which cannot receive SMS codes.

## Develop

Needs [uv](https://docs.astral.sh/uv/). Run from `api/`.

| Task | Command |
|---|---|
| Install | `uv sync` |
| Tests | `uv run pytest` (needs `docker compose up -d db`) |
| Lint | `uv run ruff check .` |
| Format | `uv run ruff format .` |
| Type-check | `uv run pyright` |
| New migration | `uv run alembic revision --autogenerate -m "what changed"` |
| Apply migrations | `uv run alembic upgrade head` |

Tests use a separate database, `satmart_test`, rebuilt from the migrations on
every run.

Migrations run before new code goes live, so each one must work with the code
still running: add a column, use it in the next deploy, drop the old one later.
The single-shop migration (`75333a4c0408`) is the one exception; see
[deploy/README.md](deploy/README.md#the-one-exception-the-single-shop-migration).

## Operator commands

| Command | Does |
|---|---|
| `python -m app.cli setup-shop --owner-subject <supabase-user-id> [--name "SAT MART"]` | Name the shop and make someone its owner. Safe to run again |
| `python -m app.cli create-agent-key --name "Shop PC"` | Create a sync agent key (shown once) |
| `python -m app.cli expire-orders` | Cancel unpaid online orders now |

In production these run as the `satmart-cli` Cloud Run job (see
[deploy/README.md](deploy/README.md)). Create agent keys in the dashboard
instead, so the key is not printed into the logs.

## Configuration

Environment variables. For running outside Docker, put them in `api/.env`
(ignored by git). Never commit a secret.

| Variable | Needed | Default | What it is |
|---|---|---|---|
| `DATABASE_URL` | yes | | `postgresql+asyncpg://user:password@host:port/db`. Production: Supabase session pooler |
| `ENVIRONMENT` | | `local` | `local`, `test` or `production`. Production refuses to start with unsafe settings |
| `LOG_LEVEL` | | `INFO` | |
| `APP_VERSION` | | `dev` | Set by the deploy |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | | `5`, `10` | Database connections per instance |
| `AUTH_JWKS_URL` or `AUTH_JWT_SECRET` | one | | How login tokens are checked. Use `AUTH_JWKS_URL` (locally too); `AUTH_JWT_SECRET` is only for old Supabase projects and the browser tests |
| `AUTH_ISSUER` | production | | Expected token issuer |
| `AUTH_AUDIENCE` | | `authenticated` | Expected token audience |
| `MEDIA_BACKEND` | production | `local` | `local` (folder served at `/media`, dev only) or `supabase` |
| `MEDIA_LOCAL_DIR` | | `.media` | Folder for `local` |
| `MEDIA_BUCKET` | | `images` | Public bucket for `supabase` |
| `MEDIA_PUBLIC_BASE_URL` | | | Base address for image URLs, e.g. a CDN |
| `SUPABASE_URL`, `SUPABASE_SERVICE_KEY` | for `supabase` | | Used only to upload images. Secret |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | online payments | | Without them the shop takes cash only. Secret |
| `RAZORPAY_WEBHOOK_SECRET` | online payments | | Checks Razorpay's webhook calls. Secret |
| `SEND_SMS_HOOK_SECRET` | SMS sign-in | | Checks Supabase's "Send SMS" hook calls (`v1,whsec_...`). Secret |
| `MSG91_AUTH_KEY` | SMS sign-in | | MSG91 authkey, for sending sign-in codes. Secret |
| `MSG91_OTP_TEMPLATE_ID` | SMS sign-in | | MSG91 OTP template (DLT-approved) the codes are sent with |
| `FCM_SERVICE_ACCOUNT` | push | | Firebase service account JSON. Secret |
| `DASHBOARD_URL` | | | Used in notification and invite links |
| `CORS_ORIGINS` | dashboard | | Dashboard addresses, comma-separated. `*` is refused |
| `TRUSTED_PROXY_HOPS` | Cloud Run | `0` | Proxies in front of the API. Cloud Run: `1`; with Cloudflare: `2` |
| `TASKS_SERVICE_ACCOUNT`, `TASKS_AUDIENCE` | production | | Lets only Cloud Scheduler call `/internal/tasks/...` |
| `TASKS_TOKEN` | if no OIDC | | Shared token for `/internal/tasks/...`. Secret |
| `FINGERPRINT_SECRET` | production | | 32+ characters. Secret |

The full checks are in `api/app/core/config.py`.

## Sync agent

`agent/` runs on the shop PC next to Turnover Center. It only reads from it.

1. Create an agent key in the dashboard's Sync screen.
2. Copy `agent/config.toc.example.json` to `agent/config.json` and fill in
   `api_url` (must be `https://`), `api_key` and the database login.
3. Run from `agent/`:

| Task | Command |
|---|---|
| Check address and key | `python sync.py --check` |
| Preview the upload | `python sync.py --dry-run` |
| Sync once | `python sync.py --once` |
| Schedule every 5 minutes | `powershell -ExecutionPolicy Bypass -File windows\setup_sync.ps1` |
| Tests | `python -m unittest discover -s tests` |

If a sync fails with `sync.mass_repricing`, the price column is usually mapped
wrongly in `config.json`.

## Layout

```
api/
  app/
    core/        settings, database, errors, logging, middleware
    modules/     one folder per area: addresses, catalogue, diagnostics,
                 health, identity, media, notifications, orders, payments,
                 shop, stats, sync, tasks
    api_docs.py  conventions and error codes shown in Swagger
    cli.py       operator commands
    main.py      entry point
  migrations/    Alembic (the only way the schema changes)
  tests/
agent/           sync agent for the shop PC
deploy/          production setup and go-live checklist
```

Inside a module: `router` (HTTP) → `service` (rules, transactions) →
`repository` (SQL). A module does not read another module's tables.

Business limits are constants at the top of their module, e.g. order limits in
`app/modules/orders/service.py`, sync safeguards in
`app/modules/catalogue/ingest.py`, role permissions in
`app/modules/shop/permissions.py`.

## Deploy

Every push to `main` that passes CI is deployed to Cloud Run. One-time setup:
[deploy/README.md](deploy/README.md). Launch checklist:
[deploy/GO-LIVE.md](deploy/GO-LIVE.md).
