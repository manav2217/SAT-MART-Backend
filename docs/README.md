# SAT MART backend: the full picture

These pages explain how the backend works, where each part runs, and what to
watch out for. They are written for review, in simple words. For the exact
commands, see [../deploy/README.md](../deploy/README.md).

Written on 10 December 2026, from the code at commit `935f1ef`. Updated on
21 December 2026 for the move to one shop (no tenants or stores; migration
`75333a4c0408_single_shop`).

| Page | What it answers |
|---|---|
| [1. Deployment and platforms](01-deployment.md) | What runs where, how a new version goes live, where secrets are kept |
| [2. Logs and debugging](02-logs-and-debugging.md) | Where logs go, how to find a problem, and the gaps found in logging |
| [3. Features](03-features.md) | Every feature and how it works step by step |
| [4. Database](04-database.md) | Tables, how they connect, safety rules, migrations, backups |
| [5. Authentication](05-authentication.md) | How customers, staff, the shop PC and the scheduler prove who they are |
| [6. Other things to know](06-other-things-to-know.md) | Risks, open tasks, limits, and good habits |

These pages hold no passwords or keys. Project IDs are listed because they are
not secret, but the repository is public, so never add a secret here.

## The backend in one minute

- The backend is one program, **the API**, written in Python (FastAPI). It
  runs on **Google Cloud Run** in Mumbai.
- All data is in **Supabase PostgreSQL**. Only the API talks to the database.
  The apps never do.
- People sign in with **Supabase Auth**. The API only checks their login token.
- Product images are stored in **Supabase Storage**.
- Online payments go through **Razorpay**.
- Push notifications go through **Firebase Cloud Messaging**.
- A small program, **the sync agent**, runs on the shop PC. It reads items,
  prices and stock from the billing software (Turnover Center) and sends them
  to the API every 5 minutes.
- **Cloud Scheduler** calls the API on a timer for background work (cancel
  unpaid orders, send push, clean old rows).
- Every push to the `main` branch on GitHub that passes the tests is deployed
  automatically.

```mermaid
flowchart LR
  APP[Customer app] -->|token| API
  WEB[Staff dashboard] -->|token| API
  AGENT[Sync agent on shop PC] -->|agent key| API
  SCHED[Cloud Scheduler] -->|Google token| API
  API[API on Cloud Run] --> DB[(Supabase PostgreSQL)]
  API --> STORE[(Supabase Storage)]
  API --> RZP[Razorpay]
  RZP -->|webhook| API
  API --> FCM[Firebase push]
  APP -->|sign in| AUTH[Supabase Auth]
  WEB -->|sign in| AUTH
```

## Where things are in the code

| You want to find... | Look in |
|---|---|
| Start of the program | `api/app/main.py` |
| All settings and their checks | `api/app/core/config.py` |
| Logging format | `api/app/core/logging.py` |
| Request id and request log line | `api/app/core/middleware.py` |
| Error format | `api/app/core/errors.py` |
| Database connection | `api/app/core/db.py` |
| Database logins and row security | `api/app/core/db_roles.py` |
| One feature (orders, catalogue, ...) | `api/app/modules/<feature>/` |
| Roles and what each role can do | `api/app/modules/shop/permissions.py` |
| Order status rules | `api/app/modules/orders/state.py` |
| Order limits | top of `api/app/modules/orders/service.py` |
| Sync safety limits | top of `api/app/modules/catalogue/ingest.py` |
| Table changes (migrations) | `api/migrations/versions/` |
| Admin commands | `api/app/cli.py` |
| Sync agent | `agent/sync.py` |
| Tests and deploy pipelines | `.github/workflows/ci.yml`, `.github/workflows/deploy.yml` |

Inside each feature folder the code is split the same way:
`router.py` (the web addresses) → `service.py` (the rules) →
`repository.py` (the SQL). `models.py` holds the tables.
