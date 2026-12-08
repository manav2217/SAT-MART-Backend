# SAT MART backend

The API that owns all data and business rules. The mobile app, the web
dashboard and the shop-PC sync agent only talk to this API.

Design: `../docs/13-target-architecture.md`. Plan: `../docs/14-phase-1-plan.md`.

## Layout

```
api/
  app/
    core/        settings, database, logging, request middleware
    modules/     one folder per feature area (health so far)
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

## Configuration

Every setting is an environment variable. No secret is ever committed. For
running outside Docker, put them in `api/.env` (ignored by git).

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `DATABASE_URL` | yes | | SQLAlchemy URL, `postgresql+asyncpg://user:password@host:port/dbname`. Local: `postgresql+asyncpg://satmart:satmart@localhost:5433/satmart`. Production: Supabase's "Session pooler" connection string with the scheme changed to `postgresql+asyncpg://`, stored as a secret on the host |
| `DB_SCHEMA` | no | `app` | Schema that holds all of this API's tables |
| `ENVIRONMENT` | no | `local` | `local`, `test` or `production` |
| `LOG_LEVEL` | no | `INFO` | |
| `APP_VERSION` | no | `dev` | Set by the deploy pipeline |
| `DB_POOL_SIZE` | no | `5` | Database connections kept open per API instance |

## Hosting

- API: Google Cloud Run (Mumbai), from the image built by `api/Dockerfile`.
- Database: the existing Supabase PostgreSQL. All tables live in the `app`
  schema, which Supabase's own data API does not expose.
