# 5. Authentication (who is calling?)

Four kinds of callers. Each proves itself in a different way.

| Caller | How it proves who it is | Checked in |
|---|---|---|
| Customer (mobile app) | Supabase login token (phone + OTP) | `identity/tokens.py`, `identity/deps.py` |
| Staff (web dashboard) | Supabase login token (phone + SMS code; owners and managers may also set a password) | same, plus role check in `shop/context.py` |
| Shop PC (sync agent) | Agent key | `sync/deps.py`, `sync/keys.py` |
| Cloud Scheduler | Google ID token | `tasks/auth.py` |

Public catalogue addresses (`/v1/shop/...`) need no sign-in.

## Customers and staff: Supabase tokens

```mermaid
sequenceDiagram
  participant User as App / Dashboard
  participant Auth as Supabase Auth
  participant API
  User->>Auth: sign in (phone + SMS code, or phone + password)
  Auth-->>User: access token (JWT)
  User->>API: request with header Authorization: Bearer <token>
  API->>Auth: get public keys (JWKS), cached
  API->>API: check signature, issuer, audience, expiry
  API->>API: find or create the user row
```

- **The API never sees passwords or OTPs.** Supabase does the sign-in. The API
  only checks the token.
- The token is checked with Supabase's **public keys** (JWKS, ES256/RS256).
  No shared secret is stored in the API. Keys are cached.
- Checked every time: the signature, `exp` (not expired), `iss` (made by our
  Supabase project), `aud` (`authenticated`), and `sub` (the user id) must exist.
- On the first valid request, a row in `users` is created, linked by
  `auth_subject` = Supabase user id. Phone and email are refreshed from the
  token when they change.
- The token is sent in the `Authorization` header, **never in cookies**. So
  CORS credentials are off and cross-site request tricks do not work.
- A bad or expired token gets `401` with code `auth.invalid_token`. The apps
  then refresh the token or ask the user to sign in again.

Settings: `AUTH_JWKS_URL`, `AUTH_ISSUER`, `AUTH_AUDIENCE`.

## Staff: roles (authorisation)

Being signed in is not enough for staff screens. Every `/v1/admin/...`
address:

1. checks the token (above);
2. finds the user's **membership** (their one staff role);
3. checks the role has the needed **permission**.

No membership, or the wrong role → `403` with code `auth.forbidden`.

The role table is on [page 3](03-features.md#2-the-shop-and-staff-roles).
Code: `shop/permissions.py` (rules) and `shop/context.py` (the check).

How staff get a role: the owner invites their mobile number, they sign in with
that number, and accept with the one-time code. Supabase only puts a number in
the token once it is confirmed by an SMS code, so nobody can accept an
invitation made to someone else's number (and they would need the code too).

### How people sign in

Everyone uses their mobile number; there is no email sign-in.

| Who | Where | How |
|---|---|---|
| Customers | Mobile app | Number + SMS code |
| Staff and delivery | Dashboard | Number + SMS code |
| Owners and managers | Dashboard | Number + SMS code, or number + a password they set from the menu ("Set password") |

SMS codes are made and checked by Supabase and sent by MSG91 through the
API's "Send SMS" hook (`sms/hook.py`), which accepts only calls signed with
`SEND_SMS_HOOK_SECRET` and at most 5 minutes old.

A first SMS-code sign-in makes the login. **Forgot password** on the dashboard
signs in with an SMS code and then asks for a new password. A password adds
convenience, not a second factor: whoever receives the number's SMS codes can
sign in. A code at *every* sign-in, enforced by the API, would need Supabase's
paid phone MFA add-on.

## Shop PC: agent keys

- Made by the owner in the dashboard's Sync screen. Looks like
  `sm_agent_<12 hex>_<64 hex>`. **Shown once.**
- Only the prefix and a SHA-256 hash are stored. If the database leaked, the
  keys could not be rebuilt.
- A key can only call `/v1/agent/...` (upload items); it cannot read orders or customers.
- Max 5 active keys at once. A key can be revoked at once from the dashboard.
- `last_used_at` is updated (about once a minute) so you can see if the PC is still syncing.
- The agent refuses to send its key over plain `http://`.

## Cloud Scheduler: Google ID tokens

- Each timer call carries an ID token signed by Google for the
  `satmart-scheduler` account, valid for one hour.
- The API checks: Google signed it, it is for our API address
  (`TASKS_AUDIENCE`), and the email is exactly `TASKS_SERVICE_ACCOUNT`.
- No shared password exists that could leak.
- Anyone else calling `/internal/tasks/...` gets `404`.
- Locally, a simple `TASKS_TOKEN` is used instead.

## Razorpay webhook

Not a user, but also checked: every webhook body must carry a valid signature
made with `RAZORPAY_WEBHOOK_SECRET`. Bodies over 256 KB are refused.

## Caller IP address

Cloud Run's front end adds the real caller IP at the end of
`X-Forwarded-For`. With `TRUSTED_PROXY_HOPS=1` the API takes that last entry,
which a caller cannot fake. **If you put Cloudflare in front of the API, change
it to `2`**, or every request will look like it comes from Cloudflare. The IP
is used only for the error-report limit, and stored only as a fingerprint.

## Supabase settings that matter for security

- Phone provider **on**, codes sent by MSG91 through the Send SMS hook
  (deploy README step 9a). Email
  provider **off**: nobody signs in by email.
- Site URL and redirect URLs: only the dashboard and the app's deep link
  (waits for the dashboard address, go-live part 5).
- The Supabase **secret key** lives only in Google Secret Manager. Never in an
  app, the web build or the shop PC.
- Supabase's Data API is **off**, and all tables are in `app` with row-level
  security, so the public key built into the apps cannot read data directly.
