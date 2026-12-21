# SAT MART architecture

How the parts of SAT MART talk to each other. Endpoint details are in Swagger
(`/docs` on a local API).

## Parts

| Part | Repository | Tech | Runs on |
|---|---|---|---|
| API | [SAT-MART-Backend](https://github.com/manav2217/SAT-MART-Backend) `api/` | Python, FastAPI, PostgreSQL | Google Cloud Run (Mumbai) |
| Sync agent | [SAT-MART-Backend](https://github.com/manav2217/SAT-MART-Backend) `agent/` | Python | Shop PC (Windows), every 5 minutes |
| Staff dashboard | [SAT-MART-WebApp](https://github.com/manav2217/SAT-MART-WebApp) | React, TypeScript | Cloudflare Pages |
| Customer app | [SAT-MART-Mobile-App](https://github.com/manav2217/SAT-MART-Mobile-App) | Flutter | Android, iOS |

## Diagram

```mermaid
flowchart LR
  subgraph Clients
    APP[Customer app]
    WEB[Staff dashboard]
    AGENT[Sync agent<br/>shop PC]
  end

  TOC[(Turnover Center<br/>billing software)]
  API[SAT MART API<br/>Cloud Run]
  DB[(Supabase PostgreSQL<br/>schema app)]
  STORE[(Supabase Storage<br/>images bucket)]
  AUTH[Supabase Auth]
  RZP[Razorpay]
  FCM[Firebase Cloud Messaging]
  SCHED[Cloud Scheduler]

  APP -- sign in: phone + OTP --> AUTH
  WEB -- sign in: email + password --> AUTH
  APP -- HTTPS + JWT --> API
  WEB -- HTTPS + JWT --> API
  APP -- checkout --> RZP
  APP -. load images .-> STORE
  WEB -. load images .-> STORE

  TOC -- read only --> AGENT
  AGENT -- HTTPS + agent key --> API

  API -- verify JWT via JWKS --> AUTH
  API -- SQL --> DB
  API -- upload images --> STORE
  API -- create order --> RZP
  RZP -- webhook --> API
  API -- push --> FCM
  FCM -. notification .-> APP
  SCHED -- OIDC token --> API
```

## Rules of the system

- **The API is the only way to the data.** Apps and the agent never touch the
  database. Supabase is used for sign-in, the database and image storage only;
  its own data API is not used (all tables are in the `app` schema).
- **Who is calling.** Users sign in with Supabase and send its token; the API
  checks it against Supabase's public keys. The agent sends an agent key.
  Cloud Scheduler sends a Google ID token.
- **One shop.** The system runs one shop, SAT MART. Its name, opening and
  delivery rules are one settings row; staff roles belong to the user. There
  are no store ids in addresses, tokens or builds.
- **No realtime connection.** The dashboard asks again every 20 seconds; the
  app every 20 seconds on order screens. Push notifications cover the rest.
- **Clients are generated from the API.** The web types and the mobile client
  are generated from the API's OpenAPI description, so the API must stay
  backward compatible (old app versions stay on phones for months).

## Main flows

### Catalogue sync

1. The agent reads items from Turnover Center (CSV export or ODBC).
2. It starts a sync run, sends items in batches of 500, completes the run.
3. The API updates items and hides synced items the run did not send.
4. Safeguards: nothing is hidden if more than half the items are missing, and
   a batch that reprices more than half the items by over 50% is refused.

Stock (`items.stock`) is only changed by the sync. Orders hold stock in
`items.reserved`; what can be bought is `stock - reserved`.

### Placing and paying for an order

1. The app sends item ids and quantities (never prices) with an
   `Idempotency-Key`. The API works out prices and totals.
2. Cash order: status `placed`. Online order: status `pending_payment`, then
   the app asks the API for a Razorpay order and opens Razorpay checkout.
3. Payment is confirmed by whichever arrives first: the app's
   `/payment/verify` call or Razorpay's webhook.
4. Unpaid online orders are cancelled after the shop's payment window
   (default 15 minutes) by a scheduled job.

```
pending_payment ─► placed ─► confirmed ─► packed ─┬─► out_for_delivery ─┐
                                                  └─► ready_for_pickup ─┴─► completed
```

Any status before `completed` can go to `cancelled`. Rules:
`api/app/modules/orders/state.py`.

### Notifications

When an order changes, the API writes in the same transaction:

- a dashboard notification row (the dashboard bell reads these), and
- an outbox row for push.

Push is sent right after the request, and the `deliver-notifications` job
retries failures (1, 2, 4, 8, 16 minutes). Devices register with
`PUT /v1/me/devices`.

### Scheduled jobs

Cloud Scheduler calls the API:

| Path | Schedule | Does |
|---|---|---|
| `/internal/tasks/expire-orders` | every 5 min | Cancels unpaid online orders |
| `/internal/tasks/deliver-notifications` | every minute | Sends and retries push |
| `/internal/tasks/cleanup` | daily 03:30 IST | Deletes old error reports (30 days) and sent notifications (7 days) |

## Deployment

| Part | How |
|---|---|
| API | Push to `main` → CI → Deploy workflow: build image, run migrations job, deploy Cloud Run service. See [deploy/README.md](deploy/README.md) |
| Dashboard | `scripts/deploy.sh` in the web repository (Cloudflare Pages) |
| Customer app | Manual release to Google Play and the App Store. See the mobile README |
| Sync agent | Copied to the shop PC, scheduled with `agent/windows/setup_sync.ps1` |
