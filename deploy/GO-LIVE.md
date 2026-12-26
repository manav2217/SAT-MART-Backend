# Go-live checklist

Everything to do by hand before customers and staff use SAT MART, in order.
The commands and details are in the documents linked from each step; this
page only makes sure nothing is skipped. Tick the boxes in your own copy.

## 1. Accounts and plans

- [ ] A Supabase project used only for SAT MART, on a plan with daily backups
      ([README step 11](README.md#11-backups)). Region **Mumbai
      (ap-south-1)**, next to the API; it cannot be changed later. **Enable
      Data API** off: nothing uses it, all data goes through the API.
- [ ] A Google Cloud project with billing, and a budget with email alerts
      (Billing > Budgets & alerts). The Firebase project can be the same one.
- [ ] A Razorpay account with live keys (test keys are enough until step 7).
- [ ] A Firebase project for push notifications, with an Android and an iOS app.
- [ ] A Cloudflare account for the dashboard (and, if you choose it, the rate
      limit in step 6).
- [ ] Google Play Console and Apple Developer accounts, if not already there.

## 2. Supabase sign-in

In the Supabase dashboard ([README step 9](README.md#9-supabase-sign-in-before-anyone-uses-the-system)):

- [ ] Authentication > Sign In / Providers: **Phone** on (everyone signs in by
      mobile number: customers, staff, owners). **Email** off.
- [ ] SMS codes through MSG91 ([README step 9a](README.md#9a-sign-in-codes-by-sms-msg91)):
      DLT registration and OTP template approved; `MSG91_AUTH_KEY`,
      `MSG91_OTP_TEMPLATE_ID` and `SEND_SMS_HOOK_SECRET` set on the API; the
      Send SMS hook enabled in Supabase; a code received on a real phone.
- [ ] Authentication > Sessions (or Settings): **refresh token rotation** and
      **reuse detection** on. A stolen refresh token then stops working once
      the real user's app refreshes.
- [ ] Authentication > URL Configuration: Site URL is the dashboard; redirect
      URLs list only the dashboard and the app's deep link.
- [ ] The owner's login has their mobile number. If the owner was set up with
      an email login, sign in to the dashboard once by SMS code, then run
      `setup-shop --owner-subject <that login's user id>` again (the id is in
      Authentication > Users). The old email login can then be removed from
      the Staff page.
- [ ] The secret key is only in Google Secret Manager: not in an app, the web
      build, a shop PC or a chat message.
- [ ] If an older system used this project: its `service_role` key is deleted
      or rotated, and no old app build or shop PC still holds it.

## 3. The API on Google Cloud

Follow [README](README.md) steps 1 to 7, in one terminal session:

- [ ] Accounts, the image repository's cleanup policy, secrets (including
      `satmart-fingerprint-secret`) and the scheduler service account.
- [ ] Migrations run; the API's own `satmart_api` login created and stored as
      `satmart-database-url-api`; the service deployed with it. (The API
      refuses to start as the schema's owner.)
- [ ] `curl $API_URL/readyz` answers OK.
- [ ] The three scheduled jobs created with OIDC sign-in, and their calls
      answered with 200 in the request log.
- [ ] GitHub can deploy: Workload Identity provider created (or updated with
      the `update-oidc` command for an older setup), and the GitHub
      environment `production` has required reviewers and only `main`.
- [ ] The Deploy workflow, run once by hand, is green.
- [ ] After that first deploy: one real request's `X-Forwarded-For` checked in
      the logs, to confirm `TRUSTED_PROXY_HOPS=1` picks the caller's address.

## 4. Payments

- [ ] Razorpay > Account & Settings > Payment capture: **automatic capture**
      on. The app's own payment check trusts the signed checkout result; with
      manual capture an authorised but uncaptured payment would count as paid.
- [ ] Razorpay > Webhooks: `$API_URL/v1/webhooks/razorpay` with
      `payment.captured`, `payment.failed`, `order.paid`, `refund.processed`
      and `refund.failed`, and the secret in
      `satmart-razorpay-webhook-secret` ([README step 8](README.md#8-razorpay)).
- [ ] Live key id in `RAZORPAY_KEY_ID`, live key secret in Secret Manager.

## 5. The web dashboard

See the [web README](https://github.com/manav2217/SAT-MART-WebApp#deploy):

- [ ] In `web`: `npm install --save-dev --save-exact wrangler@4`, committed.
- [ ] `scripts/deploy.sh preview`, then `scripts/deploy.sh` from a clean,
      pushed `main`.
- [ ] The API's `CORS_ORIGINS` and `DASHBOARD_URL` set to the dashboard's address.
- [ ] `curl -sI https://<dashboard>/` shows `Content-Security-Policy` naming the
      API and Supabase addresses, and `Strict-Transport-Security`.
- [ ] Signing in and a few screens work with no errors in the browser console
      (a wrong address in the policy shows up there as a blocked request).

## 6. Protection in front of the API

- [ ] A per-IP rate limit (Cloudflare or Cloud Armor), and
      `TRUSTED_PROXY_HOPS=2` once it is in front
      ([README step 10](README.md#10-rate-limiting-in-front-of-the-api)).
- [ ] Backups confirmed, and one restore tried into a spare project
      ([step 11](README.md#11-backups)).
- [ ] Uptime check on `/readyz` and the log-based error alerts set up
      ([step 12](README.md#12-knowing-when-something-breaks)).

## 7. The shop

- [ ] The shop set up with the `setup-shop` operator command (name and
      owner), the owner signed in on the dashboard.
- [ ] Shop settings filled in: name, opening, delivery area pincodes, fees,
      minimum order, payment methods, payment window.
- [ ] An agent key made in the dashboard's Sync screen (never with the
      operator command: it would land in the logs).
- [ ] On the shop PC: the agent set up with `windows\setup_sync.ps1`
      ([backend README, Sync agent](../README.md#sync-agent)), `api_url`
      starting with `https://`, `--check` and `--dry-run` clean.
- [ ] First sync seen on the Sync screen, item count about right.
- [ ] **Items at ₹0** found (dashboard Items list) and priced. Shoppers do not
      see them and cannot order them until they have a price.
- [ ] Staff invited from the Staff screen and joined with their invitation
      links. Anyone invited before invitation codes existed must be invited
      again: old invitations cannot be accepted.

## 8. The customer app

See the [mobile README](https://github.com/manav2217/SAT-MART-Mobile-App#release):

- [ ] `config/env.json` with the production API address, Supabase URL and
      publishable key.
- [ ] Firebase files in place (`google-services.json`,
      `GoogleService-Info.plist`), and `FCM_SERVICE_ACCOUNT` set on the API.
- [ ] Upload key made and kept safe (two places); `android/key.properties` filled in.
- [ ] Release built with `--obfuscate --split-debug-info`, symbols kept for the version.
- [ ] Internal testing track (Play) and TestFlight (Apple) builds tried on real phones.

## 9. Try it end to end

On a real phone and the real dashboard, with Razorpay in test mode first:

- [ ] Browse, search, add to cart, place a **cash** order: staff hear about it
      (push and the dashboard bell), move it through to completed; the
      customer gets the status pushes.
- [ ] Place an **online** order and pay: it shows as paid in the dashboard.
- [ ] Leave an online order unpaid: it is cancelled after the payment window
      and its stock comes back.
- [ ] Cancel an order as the customer, and as staff.
- [ ] A delivery staff member sees and completes a delivery.
- [ ] Sign out on the phone: no more pushes for that customer there.
- [ ] Switch Razorpay to live keys and pay one small real order; refund it.

## 10. First week after launch

- [ ] Daily: the Sync screen's last run is minutes old; no alert emails.
- [ ] Daily: notifications about refunds due are handled.
- [ ] Weekly: app error reports read; Dependabot pull requests reviewed.
- [ ] The Razorpay settlement matches the orders marked paid.
