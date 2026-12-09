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

## One-time setup

You need the Google Cloud CLI signed in as a project owner (`gcloud auth login`),
the GitHub CLI (`gh auth login`), and a project with billing. Run the blocks in
order, in one terminal, from the `backend` folder.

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
IMAGE=$REGION-docker.pkg.dev/$PROJECT/satmart/api:first
```

### 2. Services, image repository and accounts

```bash
gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com cloudscheduler.googleapis.com cloudbuild.googleapis.com \
  iamcredentials.googleapis.com

gcloud artifacts repositories create satmart --repository-format=docker --location="$REGION"

# The API and its jobs run as this account. It can read the secrets, nothing else.
gcloud iam service-accounts create satmart-api --display-name="SAT MART API"
# GitHub Actions deploys as this account.
gcloud iam service-accounts create satmart-deploy --display-name="SAT MART deploys"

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

gcloud secrets create satmart-tasks-token --replication-policy=automatic
gcloud secrets add-iam-policy-binding satmart-tasks-token \
  --member="serviceAccount:$RUNTIME_SA" --role=roles/secretmanager.secretAccessor
openssl rand -base64 32 | tr -d '\n' | gcloud secrets versions add satmart-tasks-token --data-file=-
```

**Database logins.** There are two, and the API never gets the powerful one:

| Secret | Login | Used by | Can |
|--------|-------|---------|-----|
| `satmart-database-url` | `postgres` (owns the `app` schema) | `satmart-migrate`, `satmart-cli` | change the schema, read the old system's tables |
| `satmart-database-url-api` | `satmart_api` | the `satmart-api` service | read and write rows in `app`, nothing else |

For the owner login: in Supabase, open Connect, choose the **Session pooler**
connection string, put the database password in it, and change
`postgresql://` to `postgresql+asyncpg://`. Use the session pooler, not the
transaction pooler (port 6543), which breaks the prepared statements the API
uses, and not the direct address, which Cloud Run cannot reach (IPv6 only).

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
;DB_POOL_SIZE=5;DB_MAX_OVERFLOW=0;TRUSTED_PROXY_HOPS=1"

SECRETS="DATABASE_URL=satmart-database-url:latest\
,SUPABASE_SERVICE_KEY=satmart-supabase-service-key:latest\
,RAZORPAY_KEY_SECRET=satmart-razorpay-key-secret:latest\
,RAZORPAY_WEBHOOK_SECRET=satmart-razorpay-webhook-secret:latest\
,FCM_SERVICE_ACCOUNT=satmart-fcm-service-account:latest\
,TASKS_TOKEN=satmart-tasks-token:latest"

# The same, with the API's own database login instead of the owner's.
API_SECRETS="${SECRETS/satmart-database-url:latest/satmart-database-url-api:latest}"
```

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
echo "Paste into Supabase > SQL Editor and run it, then press Enter."; read -r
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

API_URL=$(gcloud run services describe satmart-api --region="$REGION" --format='value(status.url)')
curl -fsS "$API_URL/readyz"
```

The SQL Editor may keep the statement, password included, in its history:
delete that entry afterwards.

`POOLER_HOST` is the host in the owner's session pooler string, e.g.
`aws-0-ap-south-1.pooler.supabase.com`. If `/readyz` fails with a password
error, check the user is `satmart_api.<project ref>`, not plain `satmart_api`.

The jobs and the API share `RUNTIME_SA`, so that account can read both
database secrets. For full separation, give the jobs their own service account
with access to `satmart-database-url`, and the API's account access to
`satmart-database-url-api` only.

Leave the old system running. Nothing in it changes until the cut-over.

### 6. Scheduled jobs

```bash
schedule() {  # name, cron (India time), path
  gcloud scheduler jobs create http "satmart-$1" --location="$REGION" \
    --schedule="$2" --time-zone=Asia/Kolkata --uri="$API_URL/internal/tasks/$3" \
    --http-method=POST --attempt-deadline=60s \
    --headers="Authorization=Bearer $(gcloud secrets versions access latest --secret=satmart-tasks-token)"
}
schedule expire-orders "*/5 * * * *" expire-orders
schedule deliver-notifications "* * * * *" deliver-notifications
schedule cleanup "30 3 * * *" cleanup
```

The token is stored in each scheduler job's settings, visible to anyone who can
view the project's scheduler. If it leaks, add a new version of
`satmart-tasks-token`, redeploy, and recreate these three jobs.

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

Then run the Deploy workflow once by hand (Actions > Deploy > Run workflow) and
check that it finishes green.

### 8. Razorpay

Razorpay > Webhooks: add `$API_URL/v1/webhooks/razorpay` with the events
`payment.captured`, `payment.failed` and `order.paid`, and the same secret as
`satmart-razorpay-webhook-secret`. Keep the old webhook until the cut-over.

### 9. Supabase sign-in, before anyone uses the new system

Supabase is now only the sign-in provider. In its dashboard:

- **Authentication > Sign In / Providers > Email:** turn on *Confirm email*.
  Staff invitations also need the one-time code from the invite link, but an
  unconfirmed address should never be able to sign in at all.
- **Authentication > URL Configuration:** set the Site URL to the dashboard
  address and list only the dashboard (and the app's deep link) as redirect URLs.
- **Project Settings > API Keys:** once the old system is switched off, create
  a new secret key and delete the legacy `service_role` key. The old dashboard
  and functions used it, so it has been in more places than it should be. The
  API never uses it, so nothing here changes.

### 10. Retire the old system's tables, after the cut-over

The old tables are in the `public` schema of this same database, with
customers' names, phones, addresses and orders. The old apps read them with
the public anon key, which is inside every old app build, so they must be
closed, not just left unused. In Supabase > SQL Editor:

1. **Freeze, at the cut-over** (after the last `import-legacy`). The old apps
   stop working; nothing is deleted.

   ```sql
   REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
   REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
   REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM anon, authenticated;
   ```

   Also delete the old edge functions, and the old Razorpay webhook.
2. **Keep a copy.** Download a backup (Database > Backups), or `pg_dump
   --schema=public` to an encrypted file, kept outside the laptop.
3. **Drop, about 30 days later** if nothing was missed: `DROP` each old table
   (list them with `\dt public.*` first), and empty and delete the old
   `product-images` bucket.
4. **Keys:** delete the legacy `service_role` key (step 9). Old shop-PC sync
   configs held it.

## Running an operator command

```bash
gcloud run jobs execute satmart-cli --region="$REGION" --wait \
  --args=import-legacy,--store-id,STORE_ID,--dry-run
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="satmart-cli"' \
  --freshness=15m --order=asc --format='value(textPayload)'
```

Do not create sync agent keys this way: the key would be printed into the
logs. Create them in the dashboard's Sync screen instead.

## Changing a setting or a secret

```bash
gcloud run services update satmart-api --region="$REGION" --update-env-vars=KEY=value
add_secret satmart-razorpay-key-secret   # new version; then redeploy to pick it up
gcloud run services update satmart-api --region="$REGION" --update-secrets=RAZORPAY_KEY_SECRET=satmart-razorpay-key-secret:latest
```

Update the two jobs the same way (`gcloud run jobs update ...`) when the
setting matters to them (the database address, or the image settings for
`import-legacy`).
