# 2. Logs and debugging

## Short answer to "are logs safe from being lost or overwritten?"

**Mostly yes.** Each log is one separate line, sent straight to Google Cloud
Logging. Nothing keeps logs in a shared variable or a file that another
function can replace. The request id is kept per request (Python
`contextvars`), so two requests running at the same time never mix their ids.

**There was one real gap**, in the most important case: when the API crashed
on a request (error 500), the crash log **lost the request id**. This is now
fixed in the code (10 December 2026), but it is live only after the fix is
pushed to `main` and deployed. Details in [Gaps found](#gaps-found) below.

## Where the logs are

| What | Where to look |
|---|---|
| API logs (every request, every error) | Google Cloud Console > Logging > Logs Explorer, resource **Cloud Run Revision**, service `satmart-api` |
| Migration job logs | Logs Explorer, resource **Cloud Run Job**, job `satmart-migrate` |
| Admin command output | Logs Explorer, resource **Cloud Run Job**, job `satmart-cli` |
| Timer (scheduler) results | Cloud Scheduler page (last result per job), or Logs Explorer resource **Cloud Scheduler Job** |
| Deploy logs | GitHub > Actions > Deploy |
| Test logs | GitHub > Actions > CI |
| Shop PC sync | On the shop PC: `agent\logs\sync.log`. Also every sync run is saved in the database and shown in the dashboard's Sync screen |
| Errors in the customer app / dashboard | Saved in the database table `app_errors`. Read with `GET /v1/admin/stores/{store_id}/app-errors` (owners) |
| Supabase sign-in problems | Supabase dashboard > Logs > Auth |
| Payment problems | Razorpay dashboard > Webhooks (delivery history) and Payments |

**How long logs are kept:** Cloud Logging keeps them **30 days** by default.
Nothing is exported elsewhere, so older logs are gone. If you need more,
create a log sink to a Cloud Storage bucket (cheap) or raise the retention of
the `_Default` bucket.

## What a log line looks like

The API writes **one JSON object per line**. Google reads it and shows the
fields. Example of the line written for every request:

```json
{"time": "2026-12-10T14:43:06+00:00", "severity": "INFO", "logger": "app.request",
 "message": "request", "request_id": "23d78313b156...", "tenant_id": "0193...",
 "method": "POST", "path": "/v1/orders", "status": 201, "duration_ms": 84.2}
```

| Field | Meaning |
|---|---|
| `severity` | `INFO`, `WARNING`, `ERROR`. Google uses it for colours, filters and alerts |
| `logger` | Which part of the code wrote it, e.g. `app.modules.payments.service` |
| `request_id` | Unique id of the request. The same id is sent back to the caller in the `X-Request-ID` header and in every error body |
| `tenant_id` | Which business the request was for (empty for public or customer requests) |
| `exception` | Full error trace, when there is one. Kept inside one line, so it is never split |

## How to debug a problem, step by step

1. **Get the request id.** Every API answer has an `X-Request-ID` header, and
   every error body has `"request_id"`. Ask the app/dashboard user for it, or
   find it in the browser's Network tab.
2. **Search it in Logs Explorer:**
   ```
   resource.type="cloud_run_revision"
   resource.labels.service_name="satmart-api"
   jsonPayload.request_id="PASTE_ID_HERE"
   ```
3. **No id? Search errors by time:**
   ```
   resource.type="cloud_run_revision"
   resource.labels.service_name="satmart-api"
   severity>=ERROR
   ```
4. **Look at the error `code`** in the error body (for example
   `order.out_of_stock`). Codes are stable. All codes are listed in Swagger
   (local only, `/docs`) and in `api/app/api_docs.py`.
5. **Check which version was live** at that time: `/healthz` shows `version`
   (the git commit).

### Which problems write which log

| Situation | Logged? | Severity |
|---|---|---|
| Every request (address, status, time taken) | Yes, one line | INFO |
| Expected errors (4xx, e.g. not signed in, out of stock, bad input) | Only the request line with its status. The reason is in the answer to the caller, not in the log | INFO |
| Crash / bug (500) | Yes, with full trace | ERROR |
| Database not reachable on `/readyz` | Yes, with trace | ERROR |
| Razorpay did not answer, or opened an order for the wrong amount | Yes | ERROR |
| Payment amount does not match the order | Yes | ERROR |
| Customer paid twice for one order | Yes, and a notice in the dashboard | ERROR |
| Each Razorpay webhook | Yes, with what was done | INFO |
| Push to one phone failed | Yes | WARNING |
| Push given up after 6 tries | Yes | ERROR |
| Sending push right after a request failed | Yes, with trace (the timer retries) | ERROR |

## Gaps found

### Gap 1: crash logs lost the request id (fixed, waiting for deploy)

**What happened before the fix.** When code crashed with an unexpected error,
the API answered 500. But:

- the `"unhandled error"` log line has `"request_id": null`;
- the 500 answer has **no** `X-Request-ID` header, and `"request_id": null`
  in its body.

So when a user reports "something went wrong", you cannot jump from their
request to the crash trace. You have to guess by time. When many requests
happen at the same moment, this is exactly the "log is there but I cannot
connect it" problem.

**Why.** The request id is set and cleared by our middleware
(`api/app/core/middleware.py`). The catch-all 500 handler
(`api/app/core/errors.py`) is run by the framework (Starlette) **outside** our
middleware, after the id is already cleared.

I checked this by running the API code locally with a test route that
crashes. Result: the request line had the id, the crash line and the answer did not.

**The fix.** Our middleware now catches unexpected errors itself, while the
request id is still set. It logs the crash once (with the id and the full
trace) and sends the 500 answer with the id in the header and the body. The
old handler stays only as a last resort. As a bonus, the 500 answer now passes
through CORS, so the dashboard can read it in the browser.

Tests: `api/tests/test_crash_logging.py`. They fail on the old code and pass
on the new code.

### Gap 2: the same crash was also printed as plain text (fixed, waiting for deploy)

Before the fix, the framework passed the error on to the web server
(uvicorn), which printed the trace again as plain text. On Cloud Run, plain
multi-line text is split into **one log entry per line**, without a proper
severity. So one crash could show as 1 good JSON entry plus 20–40 small
broken entries.

**The fix.** The crash no longer reaches uvicorn (Gap 1 fix). Also, uvicorn's
own messages (startup, shutdown, its errors) now go through our JSON format
(`api/app/core/logging.py`), so they are one entry each with a severity.

### Gap 3: our logs are not grouped with Google's request entry (improvement)

Cloud Run also writes its own entry for each request (with status, latency,
IP). Our JSON lines do not carry Google's trace id, so Logs Explorer does not
show them together under that request. You can still search by `request_id`.

**Fix.** Read the `X-Cloud-Trace-Context` header in the middleware and add a
`logging.googleapis.com/trace` field to every line.

### Gap 4: no alerts are set up yet

Nobody is told when errors happen. [../deploy/README.md](../deploy/README.md)
step 12 lists the alerts to create (uptime check on `/readyz`, alert on
`severity>=ERROR`, scheduler failures). This is part 6 of go-live and not done yet.

### Smaller notes

- The request line has no user id or caller IP. Google's own request entry has
  the IP. If you often need "which customer was this", adding the user id
  would help.
- Expected errors (4xx) do not log the reason. Usually fine; the reason is in
  the answer and in the `code`.
- Admin commands (`satmart-cli`) print plain text, not JSON. Fine for a job.
  Do **not** create agent keys with it: the key would be printed into the logs.

## The shop PC (sync agent) logs

- Written to `agent\logs\sync.log` and the screen.
- The file **is not overwritten**. It is rotated: when it reaches 1 MB it is
  renamed to `sync.log.1` and a new file starts. 5 files are kept (about 5 MB).
  At about 10 lines per run, every 5 minutes, that is roughly 2 weeks of history.
- When a sync fails, the agent also reports the failure to the API, so the
  dashboard's Sync screen shows it with a message (first 500 characters).
- If the shop PC is off or has no internet, nothing reaches the API. The only
  sign is that the last sync in the dashboard is old. Check it daily until an
  alert exists.
