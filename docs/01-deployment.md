# 1. Deployment and platforms

## Which platform runs what

| Platform | What runs there | Name / ID |
|---|---|---|
| **Google Cloud** (project `sat-mart`, number `92159823489`, region `asia-south1` Mumbai) | The API, the migration job, the admin command job, the timers, the secrets, the Docker images, the logs | see table below |
| **Supabase** (project ref `nufwjovcrhhmzdcexvab`) | PostgreSQL database, user sign-in (Auth), image storage | schema `app`, bucket `images` |
| **Razorpay** | Online payments (UPI, card, ...) | webhook to `/v1/webhooks/razorpay` |
| **MSG91** | Sends sign-in codes by SMS | Supabase's Send SMS hook calls `/v1/webhooks/supabase/send-sms`, which calls MSG91 |
| **Firebase** (same Google project `sat-mart`) | Push notifications to the customer app | uses the `satmart-fcm-service-account` secret |
| **GitHub** (`manav2217/SAT-MART-Backend`, public) | The code, the tests (CI), the automatic deploy | workflows `CI` and `Deploy` |
| **Cloudflare Pages** | The staff dashboard (web repo, not the backend) | planned: `satmart-dashboard.pages.dev` |
| **Shop PC (Windows)** | The sync agent, every 5 minutes | Windows Task Scheduler |

### The Google Cloud parts, one by one

| Part | Type | What it does |
|---|---|---|
| `satmart-api` | Cloud Run **service** | The API itself. Answers all web requests. Address: `https://satmart-api-92159823489.asia-south1.run.app` |
| `satmart-migrate` | Cloud Run **job** | Runs the database migrations (`alembic upgrade head`). Runs on every deploy, before the new API goes live |
| `satmart-cli` | Cloud Run **job** | Runs admin commands on demand, e.g. `setup-shop` |
| `satmart` | Artifact Registry | Stores the Docker images. Keeps the newest 10, deletes images older than 30 days |
| `satmart-expire-orders` | Cloud Scheduler | Every 5 minutes: cancels online orders that were not paid in time |
| `satmart-deliver-notifications` | Cloud Scheduler | Every minute: sends push notifications and retries failed ones |
| `satmart-cleanup` | Cloud Scheduler | Every day 03:30 India time: deletes old error reports and old sent notifications |
| Secret Manager | Secrets | All passwords and keys (list below) |
| Cloud Logging | Logs | All logs of the API and the jobs (see [page 2](02-logs-and-debugging.md)) |

### Service accounts (the "robot users" in Google Cloud)

| Account | Used by | Allowed to |
|---|---|---|
| `satmart-api@sat-mart.iam.gserviceaccount.com` | The API and both jobs | Read the secrets. Nothing else |
| `satmart-deploy@...` | GitHub Actions | Push images and deploy to Cloud Run |
| `satmart-scheduler@...` | Cloud Scheduler | Has no roles. It only signs the timer calls so the API knows they are real |

## API size and cost settings

| Setting | Value | Meaning |
|---|---|---|
| CPU / memory | 1 CPU, 512 MB | Per running copy |
| Min instances | 0 | When nobody uses it, nothing runs and nothing is paid. The first request after a quiet time is slower (cold start, a few seconds) |
| Max instances | 3 | At most 3 copies run at the same time |
| Concurrency | 40 | One copy serves up to 40 requests at once |
| DB connections | 5 per copy, no extra | At most 15 connections in total, inside the Supabase pooler limit |
| Budget alert | ₹500 / month | Only sends an email. It does **not** stop anything |

## How a new version goes live

Every push to `main` starts this chain. Nobody needs to run commands by hand.

```mermaid
flowchart TD
  A[Push to main] --> B[CI workflow: lint, format, type check, tests, migration check, image build]
  B -->|green| C[Deploy workflow starts]
  B -->|red| X[Stops. Nothing is deployed]
  C --> D[Build Docker image, push to Artifact Registry]
  D --> E[Run job satmart-migrate and wait]
  E --> F[Deploy satmart-api with the new image]
  F --> G[Point satmart-cli at the new image]
  G --> H[Call /readyz to check the API reaches the database]
```

Important details:

- **Migrations run first, then the new code.** For a short time the old code
  runs on the new tables. So a migration must never break the old code. Rule:
  add a column first, use it in the next deploy, remove the old one later.
  The one exception is the single-shop migration (`75333a4c0408`): it drops
  the old store tables, so the old version fails for the minute or two of the
  deploy ([details](../deploy/README.md#the-one-exception-the-single-shop-migration)).
- **One deploy at a time.** A second deploy waits; a running one is never
  cancelled half way.
- **Only `main` of this repository can deploy.** Pull requests, and forks with
  a branch also called `main`, cannot reach production.
- **No stored Google key in GitHub.** GitHub signs in to Google with a
  short-lived token (Workload Identity).
- **Each image is tagged with the git commit.** `/readyz` and `/healthz` show
  the first 12 characters as `version`, so you can always see which commit is live.
- **Settings stay on the service.** A deploy only changes the image and
  `APP_VERSION`. Environment variables and secrets are set once (see
  [../deploy/README.md](../deploy/README.md), step 4).

### How to roll back a bad version

Cloud Run keeps old versions (revisions). In Google Cloud Console > Cloud Run >
`satmart-api` > Revisions, send 100% of traffic to the previous revision. Or
revert the commit on `main` and let the pipeline deploy again.

Be careful: rollback does not undo a migration. That is why every migration
must work with the old code too. Once the single-shop migration has run, no
revision from before it can be brought back: they need the tables it dropped.

## Where the secrets are

All secrets are in **Google Secret Manager**. They are given to the API as
environment variables when it starts. They are never in the code.

| Secret | What it is | Used by |
|---|---|---|
| `satmart-database-url` | Database address with the **owner** login (`postgres`) | migrate job, cli job |
| `satmart-database-url-api` | Database address with the **limited** login (`satmart_api`) | the API |
| `satmart-supabase-service-key` | Supabase secret key, for image upload only | API |
| `satmart-razorpay-key-secret` | Razorpay key secret | API |
| `satmart-razorpay-webhook-secret` | Checks that webhook calls really come from Razorpay | API |
| `satmart-fcm-service-account` | Firebase account file, for push | API |
| `satmart-fingerprint-secret` | Makes one-way fingerprints of caller IPs (for error report limits) | API |

To change a secret: add a new version in Secret Manager, then update the
service so it reads it (commands in [../deploy/README.md](../deploy/README.md),
"Changing a setting or a secret"). A new secret version is **not** picked up
until the service is updated or redeployed.

Normal (not secret) settings, such as `ENVIRONMENT=production`,
`CORS_ORIGINS`, `AUTH_JWKS_URL`, `TRUSTED_PROXY_HOPS=1`, are plain environment
variables on the service. The full list with meanings is in
[../README.md](../README.md) ("Configuration").

## Safety checks when the API starts

In production the API **refuses to start** when settings are unsafe. Examples:

- it runs on Cloud Run but `ENVIRONMENT` is not `production`;
- the database login is too powerful (owner, superuser, or skips row security);
- `CORS_ORIGINS` contains `*` or is not a full address;
- no way to check login tokens, or `AUTH_ISSUER` is not set;
- no way to check that timer calls come from Cloud Scheduler;
- the fingerprint secret is missing or shorter than the minimum;
- images would be saved on the container's own disk (`MEDIA_BACKEND=local`),
  which is lost on every deploy.

All checks are in `api/app/core/config.py` and `api/app/core/db_roles.py`.
If a deploy fails at "Deploy the API", look at the logs for "Refusing to start".

## Health checks

| Address | Checks | Use |
|---|---|---|
| `/healthz` | The program is running. Does not touch the database | Quick "is it alive" |
| `/readyz` | The program can reach the database. Answers 503 if not | Uptime check, deploy check |

## Running locally

```bash
docker compose up --build
```

This starts PostgreSQL (port 5433) and the API (http://localhost:8000) with
live reload. Swagger (all endpoints, try them in the browser) is at
http://localhost:8000/docs. Swagger is **off in production** on purpose.

## Deployment status (10 December 2026)

Go-live follows [../deploy/GO-LIVE.md](../deploy/GO-LIVE.md), part by part.

| Part | Status |
|---|---|
| 1. Accounts (Supabase, Google Cloud, Razorpay, Cloudflare) | Done. Play Store, Apple and Firebase apps moved to part 8 |
| 2. Supabase sign-in | Done. Site URL waits for the dashboard address (part 5) |
| 3. API on Google Cloud | Done and live. Still open: approval gate on the GitHub `production` environment, and one check of `X-Forwarded-For` in the logs |
| 4. Payments (Razorpay webhook, live keys) | Not done |
| 5. Web dashboard | Not done |
| 6. Rate limit, backups, alerts | Not done |
| 7 – 10. Shop setup, apps, launch | Not done |
