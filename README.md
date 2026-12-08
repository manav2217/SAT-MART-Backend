# SAT MART backend

The API that owns all data and business rules. The mobile app, the web
dashboard and the shop-PC sync agent only talk to this API.

Design: `../docs/13-target-architecture.md`. Plan: `../docs/14-phase-1-plan.md`.

## Layout

```
api/
  app/
    core/        settings, database, logging, request middleware
    modules/     one folder per feature area: health, identity, tenancy
    cli.py       operator commands (onboarding a tenant)
    main.py      application entry point
  migrations/    Alembic migrations (the only way the schema changes)
  tests/
agent/           sync agent for shop PCs (added in milestone 2)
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

## How requests are authorised

- **Who:** the API verifies the identity provider's access token on every
  request. It never sees passwords or one-time codes.
- **Which shop:** staff endpoints are under `/v1/admin/stores/{store_id}/…`.
  The store id is checked against the caller's memberships; a store the caller
  does not work at answers 404, the same as one that does not exist.
- **What:** each role has a fixed set of permissions, defined in
  `app/modules/tenancy/permissions.py`. Endpoints declare the permission they
  need with `require(Permission.…)`.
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

## Hosting

- API: Google Cloud Run (Mumbai), from the image built by `api/Dockerfile`.
- Database: the existing Supabase PostgreSQL. All tables live in the `app`
  schema, which Supabase's own data API does not expose.
