# 6. Other things you should know

## Must do before launch

| # | What | Why | Go-live part |
|---|---|---|---|
| 1 | **Upgrade Supabase to Pro** | Free plan has no daily backups. Free projects can also be **paused** after a week with no activity, which would stop the whole system | 1 / 6 |
| 2 | **Add required reviewers** to the GitHub `production` environment | Right now every green push to `main` goes live with no human approval | 3 |
| 3 | **Check `X-Forwarded-For`** on one real request | Makes sure the API sees the real caller IP | 3 |
| 4 | **Razorpay webhook and live keys** | Without the webhook, a payment is only confirmed if the app reports it | 4 |
| 5 | **Rate limit in front of the API** (Cloudflare or Cloud Armor) | Public catalogue and sign-in routes have no request limit. Then set `TRUSTED_PROXY_HOPS=2` | 6 |
| 6 | **Alerts** (uptime on `/readyz`, `severity>=ERROR`, scheduler failures) | Today nobody is told when something breaks | 6 |
| 7 | **Try one restore** of a backup | A backup nobody has restored is only a guess | 6 |
| 8 | **Supabase Site URL / redirect URLs** | Waits for the dashboard address | 5 |

## Risks to keep in mind

- **The backend repository is public.** Anyone can read the code. That is OK
  only if no secret is ever committed. Check every commit. Consider making the
  repository private.
- **One region, one database.** If Supabase or Google Cloud Mumbai is down,
  the whole system is down. This is normal for this size; just know it.
- **The shop PC is a single point.** If it is off, prices and stock stop
  updating. Customers still see the last data. Watch the Sync screen daily.
- **Cash orders hold stock with no time limit.** Staff must complete or cancel
  them. Otherwise items look out of stock.
- **Refunds are manual.** The API tells you (dashboard notice) but staff must
  refund in Razorpay and then press "Refund made".
- **Invitations are not sent.** The owner must send the code or link (WhatsApp, etc.).
- **Every SMS code costs money** at the SMS provider, for customers and for
  staff signing in. Owners and managers can save codes by setting a password.
- **The migration and admin jobs use the same Google account as the API.** So
  that account can read both database secrets (owner and limited). For full
  separation, give the jobs their own account. Low risk now; good to fix later.
- **Budget alert does not stop spending.** It only emails. Max 3 instances
  keeps cost low, but watch the bill in the first months.

## How the system behaves (useful to know)

- **Cold starts.** With 0 minimum instances, the first request after a quiet
  time takes a few seconds longer. Setting min instances to 1 removes this but
  costs money every hour.
- **Push "right away" may wait up to a minute.** After a request, the API tries
  to send push at once in the background. On Cloud Run the CPU is mostly
  paused after the answer is sent, so this may not finish. The every-minute
  timer job then sends it. Delivery is safe; only timing varies.
- **Catalogue answers can be 30 seconds old** (cache). Orders always check fresh prices and stock.
- **No live connection (websocket).** The dashboard asks again every 20
  seconds; the app every 20 seconds on order screens. Push covers the rest.
- **Old app versions live for months on phones.** Never remove or rename a
  field or address in the API that the app uses. Add new ones instead.
- **Web and mobile API clients are generated** from the API's description
  (`create_app().openapi()`), not from a live URL (Swagger is off in production).
- **Stock is owned by the billing software.** The API never lowers `stock`
  itself; it only holds quantities in `reserved`. A completed order lowers
  stock after it is billed in Turnover Center and the next sync runs.

## Good habits

- **Never put a secret in the code, docs or chat.** Use Secret Manager.
- **Create agent keys in the dashboard**, not with the `satmart-cli` job
  (the job would print the key into the logs).
- **Every migration must work with the old code.** Add → use → remove, over three deploys.
  (The single-shop migration was a one-time exception; do not repeat it.)
- **Every new table must call `protect_table`** in its migration.
- **Every new business limit goes at the top of its module** as a named
  constant, so it is easy to find and change.
- **When a user reports a problem, ask for the request id** (shown in error
  answers). It is the fastest way to the right log line.
- **Look weekly** at: Cloud Scheduler last results, app error reports, and the bill.
- **Dependabot** opens pull requests for library updates. Merge them after CI is green.

## Useful commands

```bash
# Is the API up, and which version?
curl https://satmart-api-92159823489.asia-south1.run.app/readyz
```

```bash
# Last errors of the API
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="satmart-api" AND severity>=ERROR' --limit=20 --freshness=1d
```

```bash
# Last results of the timer jobs
gcloud scheduler jobs list --location=asia-south1 --format='table(name.basename(),state,lastAttemptTime,status.code)'
```

```bash
# Run an admin command (example: cancel unpaid orders now)
gcloud run jobs execute satmart-cli --region=asia-south1 --wait --args=-m,app.cli,expire-orders
```

More commands: [../deploy/README.md](../deploy/README.md).
