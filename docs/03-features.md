# 3. Features and how they work

All addresses start with `/v1/` unless shown otherwise.

- `/v1/shop/...` = public, anyone (no sign-in), e.g. browsing items.
- `/v1/me/...` and `/v1/orders/...` = the signed-in customer.
- `/v1/admin/...` = the shop's staff, checked by role.
- `/v1/agent/...` = the sync agent on the shop PC.
- `/internal/tasks/...` = Cloud Scheduler only.

Full list with request and answer shapes: Swagger at `/docs` on a local API.

## Feature list

| # | Feature | Who uses it | Code folder |
|---|---|---|---|
| 1 | Sign-in and profile | Everyone | `identity` |
| 2 | The shop and staff roles | Staff | `shop` |
| 3 | Staff invitations and team | Owner | `shop/members.py` |
| 4 | Shop settings (name, opening hours, open/closed, delivery, fees, payments) | Owner, manager | `shop` |
| 5 | Catalogue: items, categories, banners | Customers read, staff edit | `catalogue` |
| 6 | Image upload | Staff | `media` |
| 7 | Catalogue sync from the billing software | Shop PC | `sync`, `catalogue/ingest.py` |
| 8 | Customer addresses | Customer | `addresses` |
| 9 | Placing orders | Customer | `orders` |
| 10 | Online payment (Razorpay) | Customer | `payments` |
| 11 | Order handling by staff | Staff | `orders/admin.py` |
| 12 | Delivery screen | Delivery staff | `orders/admin.py` |
| 13 | Notifications (dashboard bell + push) | Staff, customers | `notifications` |
| 14 | Sales stats | Staff | `stats` |
| 15 | App error reports | Apps send, owner reads | `diagnostics` |
| 16 | Timed jobs | Cloud Scheduler | `tasks` |
| 17 | Health checks | Monitoring | `health` |

---

## 1. Sign-in and profile

- `GET /v1/me` – who am I. `PATCH /v1/me` – change my name.
- The first time someone calls the API with a valid token, a row in `users`
  is created for them. Phone and email are copied from the token each time.
- Details: [page 5](05-authentication.md).

## 2. The shop and staff roles

- The system runs **one shop**, SAT MART. There are no businesses or stores
  to choose between, and no shop id in any address.
- A **membership** gives a user one staff role: `owner`, `manager`, `staff`
  or `delivery`. A user has at most one. Customers have none.
- `GET /v1/me/staff` – my role and the shop's name, or `null` if I am not
  staff (the dashboard then shows the invitations screen).
- The shop's name and first owner are set with the admin command
  `setup-shop` (safe to run again; it promotes an existing member to owner).

What each role can do:

| Can... | Owner | Manager | Staff | Delivery |
|---|---|---|---|---|
| See shop, see catalogue, delivery screen | ✅ | ✅ | ✅ | ✅ |
| Edit catalogue, see and handle orders, see stats, see sync runs | ✅ | ✅ | ✅ | ❌ |
| See team, change shop settings, mark refund done | ✅ | ✅ | ❌ | ❌ |
| Invite / remove people, change roles, make agent keys, read app errors | ✅ | ❌ | ❌ | ❌ |

The only place these rules are written: `api/app/modules/shop/permissions.py`.

## 3. Staff invitations and team

1. The owner invites a **mobile number** with a role
   (`POST /admin/invitations`). Any usual form is accepted ("98765 43210",
   "+91 98765 43210"); it is kept as `+919876543210` (`app/core/phone.py`).
2. The API makes a one-time **code** and shows it **once** (plus a link if
   `DASHBOARD_URL` is set). **Nothing is sent** – the owner sends the code or
   link to the person (WhatsApp, etc.).
3. The person signs in to the dashboard with that number (SMS code). They see
   the invitation (`GET /me/invitations`) and accept it with the code.
4. They become a member with that role.

Rules: invitations last 14 days; at most 50 waiting at once; the code is
stored only as a hash. The owner can list, cancel, change roles and remove
members.

## 4. Shop settings

`GET/PATCH /admin/settings`. Fields: shop name, phone, address, shop open or
closed, opening hours, delivery on/off, pickup on/off, cash on/off, online
payment on/off, delivery fee, free delivery above amount, minimum order,
delivery pincodes, payment window (5 to 120 minutes, default 15).

Customers read the public part with `GET /v1/shop`. The time zone
(default `Asia/Kolkata`) decides what "today" means in the stats, and when the
opening hours are.

**Opening hours** (`opens_at`, `closes_at`, default 10:00 to 22:00): the same
every day, in the shop's time zone. A closing time before the opening time
means open past midnight (18:00 to 02:00). The two cannot be equal
(`shop.hours_empty`).

- Outside the hours the shop **still takes orders**. Each one records when the
  shop next opens in `scheduled_for`; the dashboard shows it as "after hours,
  start at …". Nothing else changes: stock is held and online payment is taken
  as usual.
- The **open switch** (`is_open`) is for holidays and closing early. Off: no
  orders at all (`shop.closed`), whatever the hours say.
- `GET /v1/shop` also says `open_now` (switched on and within the hours) and
  `next_opening_at` (set while switched on but outside the hours). The app uses
  them to tell customers their order will wait.

## 5. Catalogue

**Customers** (public, no sign-in):
- categories, items (search, filter by category, paging), one item, item count, banners.
- These answers may be cached for **30 seconds**, so a price or stock change
  can show up to 30 seconds late. Placing an order always uses fresh data.
- Item name search uses a trigram index, so partial words work fast.

**Staff:** create and edit categories, items and banners.

**Important rule:** for items that come from the billing software, the fields
`name, barcode, brand, unit, MRP, price, stock, GST` belong to the billing
software. The dashboard **refuses** to change them (the next sync would
overwrite the change anyway). Staff can still change image, description,
category, featured, active.

## 6. Image upload

`POST /admin/images` – up to 5 MB. The API checks it is a real
image and uploads it to the Supabase Storage bucket `images` (public). The item
or banner then stores the image path.

## 7. Catalogue sync (shop PC → API)

```mermaid
sequenceDiagram
  participant TOC as Turnover Center (billing)
  participant Agent as Sync agent (shop PC)
  participant API
  Agent->>TOC: read items (read-only)
  Agent->>API: start a sync run
  loop batches of 500
    Agent->>API: send items
  end
  Agent->>API: complete the run
  API->>API: hide items not sent in this run
```

- Runs every 5 minutes (Windows Task Scheduler).
- The agent proves itself with an **agent key** made by the owner.
- Items are matched by their code from the billing software (`external_id`).
- Items missing from a run are **hidden** (marked discontinued), never
  deleted, because old orders point to them.

**Safety limits** (in `catalogue/ingest.py`):
- If more than **half** of the items are missing from a run, nothing is
  hidden (probably a broken export, not a real change).
- If a batch changes the price of more than **half** the items by more than
  **50%**, the batch is refused with `sync.mass_repricing` (usually a wrong
  price column in the agent's config).

Staff see every run (time, counts, success or failure, message) in the
dashboard's Sync screen.

## 8. Customer addresses

`/me/addresses` – list, add, edit, delete. Up to 20 per customer. One can be
the default. An order copies the address into itself, so later edits do not
change old orders.

## 9. Placing an order

1. The app sends `POST /v1/orders` with item ids and quantities, delivery or
   pickup, cash or online, address, and an `Idempotency-Key` header.
2. The app **never** sends prices. The API reads prices from the database and
   works out the totals (in paise, whole numbers; no rounding errors).
3. The API checks: shop switched on, delivery/pickup allowed, pincode allowed,
   minimum order, enough stock, payment method allowed. Outside the opening
   hours the order is still taken, with `scheduled_for` set (see 4).
4. Stock is **held**: the quantity is added to `items.reserved`. What a
   customer can buy is `stock − reserved`. Items are locked in a fixed order,
   so two orders at the same time cannot oversell.
5. Each order gets the next number, starting at **1001**.
6. Cash order → status `placed`. Online order → `pending_payment` (see 10).

**Same request twice** (bad network, double tap): the same `Idempotency-Key`
gives back the first order, not a second one.

**Anti-spam limits** (top of `orders/service.py`):
- at most 5 orders per customer in 10 minutes;
- at most 3 open cash orders per customer (cash orders hold stock with no time limit);
- at most 50 of one item per line, at most 100 lines per order.

**Order status flow** (`orders/state.py`):

```
pending_payment ─► placed ─► confirmed ─► packed ─┬─► out_for_delivery ─┐
                                                  └─► ready_for_pickup ─┴─► completed
```

Any status before `completed` can go to `cancelled`. `completed` and
`cancelled` are final. When an order finishes or is cancelled, its held stock
is released. (A completed order is billed in the billing software, and the next
sync lowers `stock`.)

Every status change is saved in `order_events` (who, when, from, to).

The customer can see their orders (`GET /v1/orders`) and cancel while allowed.

## 10. Online payment (Razorpay)

```mermaid
sequenceDiagram
  participant App
  participant API
  participant RZP as Razorpay
  App->>API: POST /orders (online) → pending_payment
  App->>API: POST /orders/{id}/payment
  API->>RZP: create Razorpay order (amount from DB)
  API-->>App: checkout details
  App->>RZP: customer pays in Razorpay screen
  par whichever comes first
    App->>API: POST /orders/{id}/payment/verify (signed result)
  and
    RZP->>API: webhook payment.captured / order.paid
  end
  API->>API: mark paid → order becomes placed
```

- Payment is confirmed by **either** the app's verify call **or** Razorpay's
  webhook, whichever comes first. Getting both, or one twice, is safe.
- Signatures are checked with the key secret / webhook secret.
- The API checks the paid **amount** matches the order. A mismatch is logged
  as an error.
- If not paid within the payment window (default 15 min), the timer job
  cancels the order and frees the stock.
- **Refunds are automatic.** When a paid online order is cancelled, or money
  arrives that is not needed (paid twice, or paid after the order was
  cancelled), the API refunds that payment through Razorpay by itself. See
  "Automatic refunds" below.

### Automatic refunds

Code: `api/app/modules/payments/refunds.py`. Each refund is a row in
`refunds`, queued in the same transaction as the cancel (or the late payment).

1. Right after the request, and then by the every-minute job
   (`/internal/tasks/deliver-notifications`), the API asks Razorpay to refund
   the **whole** payment. The order shows "Refund started"; the money reaches
   the customer in about 5–7 working days.
2. Razorpay's `refund.processed` webhook (or the API checking every 15
   minutes) finishes it: the order becomes **Refunded**.
3. If Razorpay refuses or cannot be reached, it is tried again after 1, 5, 15,
   60 and 180 minutes. After 6 tries it is **failed**: staff get a notice and
   the order shows why, with **Try refund again**
   (`POST /v1/admin/orders/{id}/refund/retry`) and **Refund made** (for a refund
   made by hand). Both are for owners and managers.

**The same money is never refunded twice:**

- one `refunds` row per Razorpay payment, ever (unique `provider_payment_id`);
  cancelling again, or a repeated webhook, adds nothing;
- always the whole payment, and Razorpay refuses to refund more than was paid;
- before every request the API asks Razorpay for the payment's refunds and
  takes over one that exists: a request that got through before a crash, or a
  refund made by hand in Razorpay's dashboard. A payment refunded only in part
  is left to a person (failed, with a notice);
- each request carries an idempotency key (the row's id);
- a sender claims the row before calling Razorpay, so two never work on it at
  once;
- "Refund made" stops an automatic refund that has not started, and is
  refused while Razorpay is refunding.

Cash orders are not refunded through Razorpay: staff give the cash back and
press "Refund made".

## 11. Order handling by staff

- `GET /v1/admin/orders` – list orders (filter by status, search);
  `GET /v1/admin/orders/{id}` – open one.
- Move status: `POST /v1/admin/orders/{id}/status` (rules from section 9).
- `POST /v1/admin/orders/{id}/payment-received` – mark a cash order as paid.
- `POST /v1/admin/orders/{id}/refunded` – mark a refund as done by hand.
- `POST /v1/admin/orders/{id}/refund/retry` – try a failed automatic refund again.

## 12. Delivery screen

- `GET /v1/admin/deliveries` – home-delivery orders that are packed, on the way, or
  delivered in the last 24 hours.
- `POST /v1/admin/deliveries/{order_id}` with one action: `out_for_delivery`,
  `delivered`, or `cash_received`. Safe to send twice.

## 13. Notifications

When an order changes, in the **same database transaction**, the API writes:
- a **staff notice** (the bell in the dashboard reads these), and
- an **outbox row** for push to the customer's phone.

Because both are in the same transaction as the order change, a notification
is never lost and never sent for a change that failed.

Sending push:
1. Right after the request finishes, the API tries to send at once.
2. The timer job (every minute) sends anything still waiting, and retries
   failures after 1, 2, 4, 8, 16 minutes. After 6 tries it gives up (logged as ERROR).

Phones register with `PUT /v1/me/devices` (max 20 per user) and remove
themselves with `POST /v1/me/devices/unregister`. The dashboard reads and
marks notices with `GET /v1/admin/notifications` and
`POST /v1/admin/notifications/read`.

## 14. Sales stats

`GET /v1/admin/stats` – numbers for the dashboard home: sales of the last 7 days,
orders in progress, top 5 items of the last 30 days. Cancelled and unpaid
orders are not counted.

## 15. App error reports

- The customer app and dashboard send their errors to `POST /v1/app-errors`
  (sign-in optional).
- Limits: 30 reports per user and 60 per IP in 10 minutes. The IP is stored
  only as a one-way fingerprint, not the real address.
- Kept 30 days. Owners read them with `GET /v1/admin/app-errors`. **The dashboard
  has no screen for this yet.**

## 16. Timed jobs

| Address | When | What |
|---|---|---|
| `/internal/tasks/expire-orders` | every 5 min | Cancel unpaid online orders past their window, free stock |
| `/internal/tasks/deliver-notifications` | every minute | Send waiting push, retry failed ones |
| `/internal/tasks/cleanup` | daily 03:30 IST | Delete error reports older than 30 days and sent notifications older than 7 days |

Without a valid scheduler token these answer **404**, as if they did not exist.

## 17. Health checks

`/healthz` (program alive) and `/readyz` (database reachable). See
[page 1](01-deployment.md#health-checks).

## Error answers

Every error has the same shape:

```json
{"type": "about:blank", "title": "Not signed in", "status": 401,
 "code": "auth.invalid_token", "detail": "Sign in and try again.",
 "request_id": "..."}
```

`code` never changes, so the apps decide what message to show from it.
Wrong input gives `422` with a list of the wrong fields. Requests bigger than
1 MB are refused with `413` (image upload 5 MB, sync batch 4 MB).
