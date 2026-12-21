"""Text shown at the top of the Swagger page (/docs). API conventions live here,
not in the README, so they sit next to the endpoints they describe."""

DESCRIPTION = """
Owns all SAT MART data and rules. Used by the customer app, the staff
dashboard and the shop-PC sync agent.

## Sign-in

| Caller | Sends |
|---|---|
| Customer, staff | `Authorization: Bearer <Supabase access token>` |
| Sync agent | `Authorization: Bearer <agent key>` |
| Scheduler | Google ID token, or `TASKS_TOKEN` outside production |

The API serves one shop. Customer paths that browse it are `/v1/shop/...` and
need no login. Staff paths are `/v1/admin/...` and need a staff role (403
otherwise). Role permissions are in `app/modules/shop/permissions.py`.

## Conventions

- **Money** is whole paise (`2700` = ₹27.00). Stock and GST rate are decimal strings.
- **Paging:** pass `next_cursor` back as `cursor`. `null` means the last page.
- **Images:** upload first (`POST /v1/admin/images`), then save the returned `path`
  as `image_path`. Responses carry a ready `image_url`.
- **Placing an order** needs an `Idempotency-Key` header. Same key again returns
  the same order (200 instead of 201).
- **Synced items:** fields owned by the billing software cannot be changed here
  (`409 item.managed_by_sync`).
- **Caching:** public catalogue responses have `Cache-Control: public, max-age=30`.
- **Body size:** 1 MB, image uploads 5 MB, sync batches 4 MB (`413 request.too_large`).

## Errors

Every error is `application/problem+json` (RFC 9457):

```json
{"status": 409, "code": "order.out_of_stock", "title": "Tata Salt is out of stock",
 "item_id": "...", "request_id": "..."}
```

Clients decide by `code`, never by `title`. `title` can be shown to the user.
`request_id` matches the API log line.

| Code | Status | Extra fields |
|---|---|---|
| `auth.invalid_token` | 401 | |
| `auth.forbidden` | 403 | |
| `<thing>.not_found` | 404 | |
| `request.invalid` | 422 | `errors` |
| `request.too_large` | 413 | |
| `request.invalid_cursor` | 422 | |
| `server.error` | 500 | |
| `shop.closed` | 409 | |
| `order.delivery_unavailable`, `order.pickup_unavailable` | 409 | |
| `order.cod_unavailable`, `order.online_unavailable` | 409 | |
| `order.address_required` | 422 | |
| `order.pincode_not_served` | 409 | `pincode` |
| `order.item_unavailable`, `order.out_of_stock` | 409 | `item_id` |
| `order.insufficient_stock` | 409 | `item_id`, `available` |
| `order.qty_limit` | 409 | `item_id`, `max_qty` |
| `order.below_minimum` | 409 | `min_order_paise` |
| `order.price_changed` | 409 | `total_paise` |
| `order.too_many` | 429 | |
| `order.too_many_open` | 409 | `max_open` |
| `order.idempotency_key_reused` | 409 | |
| `request.invalid_idempotency_key` | 422 | |
| `order.already_in_progress`, `order.invalid_transition` | 409 | |
| `order.awaiting_payment`, `order.already_paid`, `order.not_cash` | 409 | |
| `order.not_out_yet`, `order.no_payment_due`, `order.no_refund_due` | 409 | |
| `payment.not_configured` | 503 | |
| `payment.provider_unavailable` | 502 | |
| `payment.not_online`, `payment.already_paid` | 409 | |
| `payment.order_closed`, `payment.window_closed` | 409 | |
| `payment.verification_failed`, `payment.mismatch` | 422 | |
| `invitation.wrong_code` | 422 | |
| `invitation.too_many`, `address.too_many`, `agent_key.too_many` | 409 | |
| `member.exists`, `member.last_owner`, `member.cannot_change_self` | 409 | |
| `item.managed_by_sync` | 409 | |
| `category.unknown` | 422 | |
| `image.too_large`, `image.unsupported_type`, `image.invalid_path` | 413, 415, 422 | |
| `image.storage_unavailable` | 502 | |
| `auth.invalid_agent_key` | 401 | |
| `sync_run.not_running` | 409 | |
| `sync.mass_repricing` | 409 | `repriced`, `known` |
"""
