# 5. Authentication (who is calling?)

Four kinds of callers. Each proves itself in a different way.

| Caller | How it proves who it is | Checked in |
|---|---|---|
| Customer (mobile app) | Supabase login token (phone + OTP) | `identity/tokens.py`, `identity/deps.py` |
| Staff (web dashboard) | Supabase login token (email + password) | same, plus role check in `tenancy/context.py` |
| Shop PC (sync agent) | Agent key | `sync/deps.py`, `sync/keys.py` |
| Cloud Scheduler | Google ID token | `tasks/auth.py` |

Public catalogue addresses (`/v1/stores/...`) need no sign-in.

## Customers and staff: Supabase tokens

```mermaid
sequenceDiagram
  participant User as App / Dashboard
  participant Auth as Supabase Auth
  participant API
  User->>Auth: sign in (phone+OTP or email+password)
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

## Staff: roles per store (authorisation)

Being signed in is not enough for staff screens. Every
`/v1/admin/stores/{store_id}/...` address:

1. checks the token (above);
2. finds the user's **membership** for that `store_id`;
3. checks the store and business are active;
4. checks the role has the needed **permission**;
5. builds a "store scope" that every database query must use.

No membership → `404` (the store looks like it does not exist).
Wrong role → `403` with code `auth.forbidden`.

The role table is on [page 3](03-features.md#2-businesses-stores-and-roles).
Code: `tenancy/permissions.py` (rules) and `tenancy/context.py` (the check).

How staff get a role: the owner invites their email, they sign in with that
email, and accept with the one-time code. Supabase must have **Confirm
email** on, so nobody can sign up with someone else's email and accept their invite.

## Shop PC: agent keys

- Made by the owner in the dashboard's Sync screen. Looks like
  `sm_agent_<12 hex>_<64 hex>`. **Shown once.**
- Only the prefix and a SHA-256 hash are stored. If the database leaked, the
  keys could not be rebuilt.
- One key belongs to one store. It can only call `/v1/agent/...` for that store.
- Max 5 active keys per store. A key can be revoked at once from the dashboard.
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

- Confirm email: **on**.
- Site URL and redirect URLs: only the dashboard and the app's deep link
  (waits for the dashboard address, go-live part 5).
- Phone sign-in needs an SMS provider (go-live part 2 list).
- The Supabase **secret key** lives only in Google Secret Manager. Never in an
  app, the web build or the shop PC.
- Supabase's Data API is **off**, and all tables are in `app` with row-level
  security, so the public key built into the apps cannot read data directly.
