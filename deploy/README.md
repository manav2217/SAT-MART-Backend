# Deploying the API

Production runs on Google Cloud Run in Mumbai (`asia-south1`), against the
Supabase PostgreSQL and Supabase Storage. After the one-time setup below,
every push to `main` that passes CI is deployed by
`.github/workflows/deploy.yml`:

1. build the image and push it to Artifact Registry;
2. run the migrations as the Cloud Run job `satmart-migrate`, and wait;
3. deploy the service `satmart-api` with the new image;
4. point the operator job `satmart-cli` at the new image;
5. call `/readyz`, which fails if the API cannot reach the database.

Configuration (environment variables and secrets) lives on the service and the
jobs, set once below. A deploy changes only the image and `APP_VERSION`.

Because migrations run before the new code is live, each migration must also
work with the code still running: add a column first, use it in the next
deploy, drop the old one later.

### The one exception: the single-shop migration

Migration `75333a4c0408_single_shop` (21 December 2026) breaks that rule on
purpose. It turns the multi-store database into one shop: it copies the store's
name, time zone and settings into `shop_settings`, then drops the `tenants`,
`stores` and `store_settings` tables and every `tenant_id` / `store_id`
column. The version running before it needs those, so:

- **Between the migration job and the new version going live** (a minute or
  two), the old version answers most requests with errors. Deploy it at a
  quiet time.
- **Rolling back to an older revision no longer works** after it has run: the
  old code needs the dropped tables. Fix forward instead, or restore a backup.
- It **refuses to run** if the database holds more than one store, and it
  **cannot be undone** (`downgrade` stops with an error). Take a `pg_dump`
  first ([step 11](#11-backups)) while the project has no daily backups.
- After it, give the shop its owner once with `setup-shop` (see
  [Running an operator command](#running-an-operator-command)) if no owner
  carried over.

## One-time setup

The whole launch, including the steps outside Google Cloud (Supabase,
Razorpay, the dashboard, the apps, the shop), is listed in order in
[GO-LIVE.md](GO-LIVE.md).

You need the Google Cloud CLI signed in as a project owner (`gcloud auth login`),
the GitHub CLI (`gh auth login`), and a project with billing. Run the blocks in
order, in one terminal, from the `backend` folder. Later blocks use the names
set in step 1: in a new terminal, run step 1 again first.

- Installed with Homebrew, `gcloud` may not be on the path yet (`command not
  found: gcloud`). Add it once:
  `echo 'source /opt/homebrew/share/google-cloud-sdk/path.zsh.inc' >> ~/.zshrc && source ~/.zshrc`.
- macOS Terminal runs zsh, which by default does not treat a pasted `#` as a
  comment. Run `setopt interactivecomments` once in the terminal before
  pasting the blocks below.
- Billing is pay-as-you-go with no ceiling. Add a budget with email alerts
  (Billing > Budgets & alerts, e.g. ₹500 a month). It only warns; it stops
  nothing. With `--min-instances=0` and `--max-instances=3` below, one shop's
  traffic normally stays within the free tiers.

### 1. Names

```bash
PROJECT=your-gcp-project-id
REGION=asia-south1
GITHUB_REPO=manav2217/SAT-MART-Backend
SUPABASE_REF=your-supabase-project-ref        # from the project's URL
DASHBOARD=https://your-dashboard-address      # where the web dashboard is served

gcloud config set project "$PROJECT"
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
RUNTIME_SA=satmart-api@$PROJECT.iam.gserviceaccount.com
DEPLOY_SA=satmart-deploy@$PROJECT.iam.gserviceaccount.com
SCHEDULER_SA=satmart-scheduler@$PROJECT.iam.gserviceaccount.com
# Cloud Run's address for the service, known before it exists.
API_URL=https://satmart-api-$PROJECT_NUMBER.$REGION.run.app
IMAGE=$REGION-docker.pkg.dev/$PROJECT/satmart/api:first
```

### 2. Services, image repository and accounts

```bash
gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com cloudscheduler.googleapis.com cloudbuild.googleapis.com \
  iamcredentials.googleapis.com

gcloud artifacts repositories create satmart --repository-format=docker --location="$REGION"

# Every deploy adds an image. Keep the newest 10 and delete anything older than
# 30 days, so storage does not grow without end.
cat > /tmp/satmart-cleanup.json <<'EOF'
[
  {"name": "keep-recent", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 10}},
  {"name": "delete-old", "action": {"type": "Delete"}, "condition": {"olderThan": "30d"}}
]
EOF
gcloud artifacts repositories set-cleanup-policies satmart --location="$REGION" \
  --policy=/tmp/satmart-cleanup.json --no-dry-run

# The API and its jobs run as this account. It can read the secrets, nothing else.
gcloud iam service-accounts create satmart-api --display-name="SAT MART API"
# GitHub Actions deploys as this account.
gcloud iam service-accounts create satmart-deploy --display-name="SAT MART deploys"
# Cloud Scheduler signs its calls to /internal/tasks/... as this account. It
# needs no roles: the API checks Google's signature and this account's email.
gcloud iam service-accounts create satmart-scheduler --display-name="SAT MART scheduler"

for role in roles/run.developer roles/artifactregistry.writer; do
  gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$DEPLOY_SA" \
    --role="$role" --condition=None
done
gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA" \
  --member="serviceAccount:$DEPLOY_SA" --role=roles/iam.serviceAccountUser
```

### 3. Secrets

Each value is typed at a hidden prompt, so it is not shown and not kept in the
shell history.

```bash
add_secret() {
  gcloud secrets describe "$1" >/dev/null 2>&1 || gcloud secrets create "$1" --replication-policy=automatic
  gcloud secrets add-iam-policy-binding "$1" --member="serviceAccount:$RUNTIME_SA" \
    --role=roles/secretmanager.secretAccessor >/dev/null
  printf 'Value for %s: ' "$1"; read -rs value; echo
  printf '%s' "$value" | gcloud secrets versions add "$1" --data-file=-
  unset value
}

add_secret satmart-database-url             # the owner login; see "Database logins" below
add_secret satmart-supabase-service-key     # Supabase > Project Settings > API keys > secret key
add_secret satmart-razorpay-key-secret      # Razorpay > Account & Settings > API keys
add_secret satmart-razorpay-webhook-secret  # a long random string; also typed into Razorpay
```

The Firebase service account is a JSON file, and the tasks token is generated
here and never typed:

```bash
gcloud secrets create satmart-fcm-service-account --replication-policy=automatic
gcloud secrets add-iam-policy-binding satmart-fcm-service-account \
  --member="serviceAccount:$RUNTIME_SA" --role=roles/secretmanager.secretAccessor
gcloud secrets versions add satmart-fcm-service-account --data-file=PATH/TO/firebase-service-account.json

# Key for the one-way fingerprints that limit anonymous error reports.
gcloud secrets create satmart-fingerprint-secret --replication-policy=automatic
gcloud secrets add-iam-policy-binding satmart-fingerprint-secret \
  --member="serviceAccount:$RUNTIME_SA" --role=roles/secretmanager.secretAccessor
openssl rand -base64 32 | tr -d '\n' | gcloud secrets versions add satmart-fingerprint-secret --data-file=-
```

**Database logins.** There are two, and the API never gets the powerful one:

| Secret | Login | Used by | Can |
|--------|-------|---------|-----|
| `satmart-database-url` | `postgres` (owns the `app` schema) | `satmart-migrate`, `satmart-cli` | change the schema |
| `satmart-database-url-api` | `satmart_api` | the `satmart-api` service | read and write rows in `app`, nothing else |

For the owner login: in Supabase, open Connect, choose the **Session pooler**
connection string, put the database password in it, and change
`postgresql://` to `postgresql+asyncpg://`. Use the session pooler, not the
transaction pooler (port 6543), which breaks the prepared statements the API
uses, and not the direct address, which Cloud Run cannot reach (IPv6 only).
The result looks like:

```
postgresql+asyncpg://postgres.<project ref>:<password>@aws-0-ap-south-1.pooler.supabase.com:5432/postgres
```

- Replace the password placeholder (`[YOUR-PASSWORD]` or
  `[YOUR-DATABASE-PASSWORD]`), brackets included.
- If the password contains any of `@ : / ? # % & [ ]`, percent-encode it first.
- Left as `postgresql://`, the migration fails with
  `ModuleNotFoundError: No module named 'psycopg'`: SQLAlchemy picks a driver
  the image does not have. Add the corrected value with `add_secret` again (it
  adds a new version) and re-run the migration; nothing needs recreating.

The `satmart_api` role is created by the first migration run, without a
password; step 5 gives it one and stores its address. In production the API
refuses to start if its login owns the schema, is a superuser or bypasses
row-level security.

**Login tokens.** Supabase > Project Settings > JWT Keys. If the project signs
with asymmetric keys (ECC or RSA), the `AUTH_JWKS_URL` below is all that is
needed. If it still uses the legacy shared secret, also run
`add_secret satmart-auth-jwt-secret`, remove `AUTH_JWKS_URL` from `ENV_VARS`,
and add `,AUTH_JWT_SECRET=satmart-auth-jwt-secret:latest` to `SECRETS`.

**Images.** Supabase > Storage: create a **public** bucket named `images`.

### 4. Settings shared by the service and the jobs

```bash
RAZORPAY_KEY_ID=rzp_live_or_test_key_id   # the key id is not a secret

ENV_VARS="^;^ENVIRONMENT=production;MEDIA_BACKEND=supabase;MEDIA_BUCKET=images\
;SUPABASE_URL=https://$SUPABASE_REF.supabase.co\
;AUTH_JWKS_URL=https://$SUPABASE_REF.supabase.co/auth/v1/.well-known/jwks.json\
;AUTH_ISSUER=https://$SUPABASE_REF.supabase.co/auth/v1\
;RAZORPAY_KEY_ID=$RAZORPAY_KEY_ID;CORS_ORIGINS=$DASHBOARD;DASHBOARD_URL=$DASHBOARD\
;DB_POOL_SIZE=5;DB_MAX_OVERFLOW=0;TRUSTED_PROXY_HOPS=1\
;TASKS_SERVICE_ACCOUNT=$SCHEDULER_SA;TASKS_AUDIENCE=$API_URL"

SECRETS="DATABASE_URL=satmart-database-url:latest\
,SUPABASE_SERVICE_KEY=satmart-supabase-service-key:latest\
,RAZORPAY_KEY_SECRET=satmart-razorpay-key-secret:latest\
,RAZORPAY_WEBHOOK_SECRET=satmart-razorpay-webhook-secret:latest\
,FCM_SERVICE_ACCOUNT=satmart-fcm-service-account:latest\
,FINGERPRINT_SECRET=satmart-fingerprint-secret:latest"

# The same, with the API's own database login instead of the owner's.
API_SECRETS="${SECRETS/satmart-database-url:latest/satmart-database-url-api:latest}"
```

`TASKS_SERVICE_ACCOUNT` and `TASKS_AUDIENCE` let only Cloud Scheduler, signing
as `satmart-scheduler`, call `/internal/tasks/...` (see step 6).

`TRUSTED_PROXY_HOPS=1` makes the API take each caller's address from the entry
Google's front end adds to `X-Forwarded-For`, which callers cannot forge.

`DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=0` and at most 3 instances keep the API
under 15 database connections, inside the Supabase pooler's limit on small plans.

### 5. First image, jobs and service

```bash
gcloud builds submit api --tag "$IMAGE" --region="$REGION"

gcloud run jobs create satmart-migrate --image="$IMAGE" --region="$REGION" \
  --service-account="$RUNTIME_SA" --command=alembic --args=upgrade,head \
  --set-env-vars="$ENV_VARS" --set-secrets="$SECRETS" --max-retries=0 --task-timeout=10m

# Operator commands, run on demand: gcloud run jobs execute satmart-cli --args=...
gcloud run jobs create satmart-cli --image="$IMAGE" --region="$REGION" \
  --service-account="$RUNTIME_SA" --command=python --args=-m,app.cli,--help \
  --set-env-vars="$ENV_VARS" --set-secrets="$SECRETS" --max-retries=0 --task-timeout=30m

gcloud run jobs execute satmart-migrate --region="$REGION" --wait

# The API's login. The migration created the role; give it a password here
# and store its address. Nothing is printed.
API_DB_PASSWORD=$(openssl rand -hex 32)
printf "ALTER ROLE satmart_api WITH LOGIN PASSWORD '%s';\n" "$API_DB_PASSWORD" | pbcopy
echo "Paste into Supabase > SQL Editor and RUN it. Press Enter only after it says Success."; read -r
pbcopy </dev/null
gcloud secrets create satmart-database-url-api --replication-policy=automatic
gcloud secrets add-iam-policy-binding satmart-database-url-api \
  --member="serviceAccount:$RUNTIME_SA" --role=roles/secretmanager.secretAccessor
# Same pooler address as the owner's, with user satmart_api.<project ref>.
printf 'postgresql+asyncpg://satmart_api.%s:%s@%s:5432/postgres' \
  "$SUPABASE_REF" "$API_DB_PASSWORD" "POOLER_HOST" \
  | gcloud secrets versions add satmart-database-url-api --data-file=-
unset API_DB_PASSWORD

gcloud run deploy satmart-api --image="$IMAGE" --region="$REGION" \
  --service-account="$RUNTIME_SA" --allow-unauthenticated \
  --cpu=1 --memory=512Mi --concurrency=40 --min-instances=0 --max-instances=3 \
  --set-env-vars="$ENV_VARS" --set-secrets="$API_SECRETS"

# Must match API_URL from step 1 (the scheduler's tokens are made for it).
gcloud run services describe satmart-api --region="$REGION" --format='value(status.url)'
curl -fsS "$API_URL/readyz"
```

The SQL Editor may keep the statement, password included, in its history:
delete that entry afterwards.

`POOLER_HOST` is the host in the owner's session pooler string, e.g.
`aws-0-ap-south-1.pooler.supabase.com`. If `/readyz` fails with a password
error, check the user is `satmart_api.<project ref>`, not plain `satmart_api`.

`status.url` may print Cloud Run's older address (`satmart-api-<hash>-el.a.run.app`).
Both addresses reach the service; to see that `API_URL` is one of them:
`gcloud run services describe satmart-api --region="$REGION" --format='value(metadata.annotations."run.googleapis.com/urls")'`.

**If `/readyz` answers 503**, the API is up but cannot reach the database. The
cause is in the log entry's `exception` field:

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="satmart-api" AND jsonPayload.message="could not check the database login at startup"' \
  --limit=1 --format='value(jsonPayload.exception)' | tail -4
# The stored address, password hidden:
gcloud secrets versions access latest --secret=satmart-database-url-api \
  | sed -E 's#(://[^:]+:)[^@]*@#\1****@#'; echo
```

`tenant/user satmart_api.<project ref> not found` from the pooler means the
role has no password: the `ALTER ROLE` was not run (or was run with something
else on the clipboard). Check in the SQL Editor with
`select rolname, rolcanlogin from pg_roles where rolname = 'satmart_api';`
(`rolcanlogin` false means it was not run), repeat the password block above
without the `secrets create` and `add-iam-policy-binding` lines, then restart
the service so it reads the new version:
`gcloud run services update satmart-api --region="$REGION" --update-labels=dbpass=2`.

The jobs and the API share `RUNTIME_SA`, so that account can read both
database secrets. For full separation, give the jobs their own service account
with access to `satmart-database-url`, and the API's account access to
`satmart-database-url-api` only.

### 6. Scheduled jobs

```bash
# schedule NAME CRON PATH (cron in India time)
schedule() {
  gcloud scheduler jobs create http "satmart-$1" --location="$REGION" \
    --schedule="$2" --time-zone=Asia/Kolkata --uri="$API_URL/internal/tasks/$3" \
    --http-method=POST --attempt-deadline=60s \
    --oidc-service-account-email="$SCHEDULER_SA" --oidc-token-audience="$API_URL"
}
schedule expire-orders "*/5 * * * *" expire-orders
schedule deliver-notifications "* * * * *" deliver-notifications
schedule cleanup "30 3 * * *" cleanup
```

Each call carries an ID token Google signs for `satmart-scheduler`, valid for
an hour. There is no shared secret in the jobs' settings to leak.

Check that the API accepts them. Request logs take a minute to appear:

```bash
gcloud scheduler jobs run satmart-cleanup --location="$REGION"
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="satmart-api" AND httpRequest.requestUrl:"/internal/tasks/"' \
  --limit=5 --format='table(timestamp,httpRequest.status,httpRequest.requestUrl)'
gcloud scheduler jobs list --location="$REGION" --format='table(name.basename(),state,lastAttemptTime,status.code)'
```

The task calls should answer 200. In the list, an empty `status.code` with a
`lastAttemptTime` is a success; `-1` means the job has not run yet.

A project set up with the older `TASKS_TOKEN`: create `satmart-scheduler` and
`satmart-fingerprint-secret` as above, change the service's and jobs'
variables and secrets to the ones in step 4 (removing `TASKS_TOKEN`), recreate
the three jobs with the commands above, then delete `satmart-tasks-token`.

### 7. Let GitHub Actions deploy

```bash
gcloud iam workload-identity-pools create github --location=global --display-name="GitHub Actions"
gcloud iam workload-identity-pools providers create-oidc satmart-backend \
  --location=global --workload-identity-pool=github \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
  --attribute-condition="assertion.repository == '$GITHUB_REPO' && assertion.ref == 'refs/heads/main' && assertion.job_workflow_ref == '$GITHUB_REPO/.github/workflows/deploy.yml@refs/heads/main'"
gcloud iam service-accounts add-iam-policy-binding "$DEPLOY_SA" --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/$GITHUB_REPO"

gh variable set GCP_PROJECT_ID --repo "$GITHUB_REPO" --body "$PROJECT"
gh variable set GCP_REGION --repo "$GITHUB_REPO" --body "$REGION"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --repo "$GITHUB_REPO" --body "$DEPLOY_SA"
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --repo "$GITHUB_REPO" \
  --body "projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/providers/satmart-backend"
```

Only the Deploy workflow, running from `main` of this repository, can sign in
to Google Cloud. Inside the workflow, a deploy starts only for a CI run that
came from a push to `main` of this repository, never for a pull request, not
even one from a fork whose branch is also called `main`.

A project set up before this condition existed: update the provider once.

```bash
gcloud iam workload-identity-pools providers update-oidc satmart-backend \
  --location=global --workload-identity-pool=github \
  --attribute-condition="assertion.repository == '$GITHUB_REPO' && assertion.ref == 'refs/heads/main' && assertion.job_workflow_ref == '$GITHUB_REPO/.github/workflows/deploy.yml@refs/heads/main'"
```

In GitHub > Settings > Environments, open `production` (created by the first
run) and add required reviewers, so every deploy waits for an approval, and
limit its deployment branches to `main`. If the repository is public, also set
Settings > Actions > General > "Require approval for all outside
collaborators" for workflows from forks.

Then run the Deploy workflow once by hand (Actions > Deploy > Run workflow, or
`gh workflow run deploy.yml --repo "$GITHUB_REPO" --ref main`) and check that it
finishes green, and that `curl "$API_URL/readyz"` shows the commit as `version`.

A new `workloadIdentityUser` binding can take 5 to 7 minutes to apply. A run
started sooner fails at "Build and push the image" with
`Permission 'iam.serviceAccounts.getAccessToken' denied`. If
`gcloud iam service-accounts get-iam-policy "$DEPLOY_SA"` lists the binding,
wait and re-run the failed run (`gh run rerun <run id>`); nothing else needs
changing.

### 8. Razorpay

Razorpay > Webhooks: add `$API_URL/v1/webhooks/razorpay` with the events
`payment.captured`, `payment.failed`, `order.paid`, `refund.processed` and
`refund.failed`, and the same secret as `satmart-razorpay-webhook-secret`.
(Refunds still finish without the two refund events: the API checks on them
every 15 minutes. The events just make it immediate.)

### 9. Supabase sign-in, before anyone uses the system

Supabase is now only the sign-in provider. In its dashboard:

- **Authentication > Sign In / Providers > Phone:** turn on. Customers, staff
  and owners all sign in with their mobile number and an SMS code. The codes
  are sent by MSG91 through our own hook (next section), not by a provider
  set up in Supabase.
- **Authentication > Sign In / Providers > Email:** turn off. Nobody signs in
  by email.
- **Authentication > URL Configuration:** set the Site URL to the dashboard
  address and list only the dashboard (and the app's deep link) as redirect URLs.
- **Project Settings > API Keys:** the API uses the secret key
  (`SUPABASE_SERVICE_KEY`, for image uploads). Keep it in Secret Manager only:
  never in an app, the web build or the shop PC.
- **Database:** use a project with nothing else in it. All of SAT MART's data
  is in the `app` schema; a table someone adds to `public` could be read with
  the anon key built into the apps, depending on its row-level security.

### 9a. Sign-in codes by SMS (MSG91)

Supabase makes and checks each code, then calls the API's "Send SMS" hook
(`/v1/webhooks/supabase/send-sms`, code in `api/app/modules/sms/`), which sends
it through MSG91. Supabase signs every call; the API refuses anything else.

1. **MSG91:** make an account and add credit. India's DLT rules apply: register
   the business, a 6-letter sender ID (e.g. `SATMRT`) and an OTP template such
   as `Your SAT MART code is ##OTP##. Do not share it.` on a DLT portal; MSG91's
   onboarding guides you. Approval takes days. Then add the approved template
   in MSG91 > OTP and note its **template ID**, and copy the **authkey**
   (MSG91 > Authkey).
2. **Supabase > Authentication > Auth Hooks > Send SMS hook:** type HTTPS, URL
   `$API_URL/v1/webhooks/supabase/send-sms`, and generate a secret
   (`v1,whsec_...`). Keep the page open; enable the hook after step 4.
3. **Secrets** (typed at the hidden prompt, as in step 3):

   ```bash
   add_secret satmart-msg91-auth-key          # MSG91 authkey
   add_secret satmart-send-sms-hook-secret    # the v1,whsec_... from Supabase
   ```

4. **Give them to the API**, with the template ID (not a secret):

   ```bash
   gcloud run services update satmart-api --region="$REGION" \
     --update-env-vars=MSG91_OTP_TEMPLATE_ID=<template id> \
     --update-secrets=MSG91_AUTH_KEY=satmart-msg91-auth-key:latest,SEND_SMS_HOOK_SECRET=satmart-send-sms-hook-secret:latest
   ```

   Add the same three to `ENV_VARS` and `SECRETS` (step 4) so a rebuild of
   the service keeps them.
5. Enable the hook in Supabase, then sign in once with your own number. If no
   SMS comes: Cloud Run logs for `send-sms` (a bad signature means the secret
   differs; an MSG91 error names the reason; numbers are logged as
   `+91******3210`, codes never).

Until all three are set, the hook address answers 404 and no code is sent.

### 10. Rate limiting in front of the API

The API limits orders per customer and error reports per address itself, but
the public catalogue and sign-in-only routes have no request limit. Before the
app is announced widely, put one in front:

- **Cloudflare** (simplest if the domain is already there): proxy a custom
  domain such as `api.example.in` to the Cloud Run address and add a rate
  limiting rule, e.g. 300 requests per minute per IP on `/v1/*`. Then set
  `TRUSTED_PROXY_HOPS=2`, because Cloudflare adds its own `X-Forwarded-For` hop.
- **Google Cloud Armor**: needs a global external load balancer with a
  serverless network endpoint group for `satmart-api` (a monthly cost), then a
  security policy with a `rate-based-ban` rule. Also `TRUSTED_PROXY_HOPS=2`.

Either way, point the apps' `API_URL` at the new address and add it to
`TASKS_AUDIENCE` only if the scheduler is moved to it too.

### 11. Backups

Everything the system knows is in the Supabase database (the `app` schema)
and the image bucket. The API, its jobs and the apps can all be rebuilt from git.

- **Daily backups:** Supabase > Database > Backups. Paid plans keep daily
  backups for a number of days that depends on the plan; the free plan does
  not, so do not go live on it. Check what this project's page shows.
- **Point-in-time recovery** (a Supabase add-on) restores to any minute, not
  only to last night. Worth it once real orders and payments flow.
- **A copy outside Supabase,** monthly and before risky changes. With the
  owner's session pooler address (from `satmart-database-url`):

  ```bash
  pg_dump "postgresql://OWNER_USER:PASSWORD@POOLER_HOST:5432/postgres" \
    --schema=app --format=custom --file="satmart-$(date +%F).dump"
  ```

  Keep the file somewhere private (it holds customers' phone numbers and
  addresses), and type the password at the prompt rather than in the command
  if your shell keeps history.
- **Images:** Supabase Storage is not in the database backups. Item photos can
  be uploaded again, so this is usually acceptable; otherwise copy the bucket
  now and then.

**Try a restore once** before launch, into a new, empty Supabase project:

```bash
pg_restore --no-owner --dbname="postgresql://…new project…/postgres" satmart-YYYY-MM-DD.dump
```

then run the migrations there (`DATABASE_URL=… uv run alembic upgrade head`),
which also recreates the `satmart_api` role's grants. A backup nobody has
restored is a guess.

### 12. Knowing when something breaks

| What | Where you find out | Set up |
|---|---|---|
| The API is down, or cannot reach the database | Cloud Monitoring uptime check on `$API_URL/readyz` | Monitoring > Uptime checks > Create: HTTPS, path `/readyz`, every 5 minutes; alert to your email or phone |
| Errors inside the API | Logs carry a `severity` field, so Cloud Logging sorts them | Logging > Log-based alerts: `resource.type="cloud_run_revision" AND severity>=ERROR`, at most one alert per hour |
| A deploy failed | GitHub emails the person who pushed | GitHub > Settings > Notifications: keep "Actions" on |
| A scheduled job failed (unpaid orders not expiring, pushes not sent) | Cloud Scheduler shows the last result per job | Look weekly; a log-based alert on `resource.type="cloud_scheduler_job" AND severity>=ERROR` sends it to you |
| The shop PC stopped syncing | The dashboard's Sync screen lists every run | Look daily: the last run should be minutes old |
| The apps hit errors | `GET /v1/admin/app-errors` (owners; the dashboard has no screen for it yet) | Look weekly |
| A customer paid twice, or paid for a cancelled order | A notice in the dashboard's notifications | Refund it in Razorpay, then press "Refund made" on the order |

## Running an operator command

```bash
gcloud run jobs execute satmart-cli --region="$REGION" --wait \
  --args=-m,app.cli,setup-shop,--name,"SAT MART",--owner-subject,OWNER_SUPABASE_USER_ID
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="satmart-cli"' \
  --freshness=15m --order=asc --format='value(textPayload)'
```

`--args` replaces the job's whole argument list, so it always starts with
`-m,app.cli,` followed by the command and its options.

Do not create sync agent keys this way: the key would be printed into the
logs. Create them in the dashboard's Sync screen instead.

## Changing a setting or a secret

```bash
gcloud run services update satmart-api --region="$REGION" --update-env-vars=KEY=value
add_secret satmart-razorpay-key-secret   # new version; then redeploy to pick it up
gcloud run services update satmart-api --region="$REGION" --update-secrets=RAZORPAY_KEY_SECRET=satmart-razorpay-key-secret:latest
```

Update the two jobs the same way (`gcloud run jobs update ...`) when the
setting matters to them (the database address, for example).
