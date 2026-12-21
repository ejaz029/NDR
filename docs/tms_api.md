# Dellivery TMS Sandbox API — Verified Integration Reference

**Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net`
**Authentication:** `Authorization: Bearer <api_key>` (all endpoints except `/`, `/v1/sandbox/tenants`)
**Rate Limit:** **30 requests/minute per API key** (`429` + `Retry-After`)
**Reliability:** Service returns intermittent `5xx` errors; client defaults to **28 req/min/key** safety cap, honors `Retry-After`, uses exponential backoff with jitter, attaches deterministic `Idempotency-Key` headers on writes, and **reconciles shipment state before retrying** ambiguous writes.

---

## Verified Endpoints & Schemas

Inspected directly against the live sandbox docs (`GET /`) and a disposable sandbox tenant on **2026-12-21**.

### Error Envelope (Verified on `401` and `422`)
```json
{"error": {"code": "BAD_DATE", "message": "date must be between 2026-12-21 and 2026-12-24"}}
```

### `POST /v1/sandbox/tenants` (No auth)
- **Request:** `{"name": "..."}`
- **Response (`201`):** `{"tenant_id": "...", "api_key": "<secret>", "ndr_events": 2000}`

### `GET /v1/ndr`
- **Query params:** `status=open|closed&page=1&per_page=50` OR `awb=<awb>`
- **Response (`200`):**
  ```json
  {
    "data": [
      {
        "ndr_id": "...",
        "awb": "...",
        "brand": "...",
        "reason_code": "...",
        "courier_remark": "...",
        "attempt_no": 2,
        "attempted_at": "2026-12-18T05:02:27.592Z",
        "payment_mode": "COD",
        "cod_amount": 399,
        "customer": {"name": "...", "phone": "...", "preferred_language": null},
        "address": {"line1": "...", "city": "...", "pincode": "400013"},
        "items": [{"sku": "SKU...", "name": "...", "qty": 1}]
      }
    ],
    "page": 1,
    "per_page": 2,
    "total": 2000,
    "next_page": 2
  }
  ```
  `next_page` is `null` on the last page.

### `GET /v1/shipments/{awb}`
- **Response (`200`):**
  `awb`, `brand`, `status` (observed: `"NDR"`, `"REATTEMPT_SCHEDULED"`, `"RTO_CONFIRMED"`), `payment_mode` (observed: `"COD"`, `"PREPAID_PENDING"`), `cod_amount`, `address` (`line1`, optional `landmark`, `city`, `pincode`), `next_attempt` (`null` or `{"date":"YYYY-MM-DD","slot":"morning|afternoon|evening"}`), `opted_out` (bool), optional `payment_link`, `timeline` (`[{"at","event","detail"}]`).
- **Observed timeline event names:** `DELIVERY_FAILED`, `REATTEMPT_SCHEDULED`, `ADDRESS_UPDATED`, `PAYMENT_LINK_SENT`, `CUSTOMER_OPTED_OUT`.

### `GET /v1/pincodes/{pincode}`
- **Response (`200` even for invalid/unserviceable pincodes):**
  - Valid & serviceable (`400021`): `{"pincode":"400021","valid":true,"serviceable":true}`
  - Valid & unserviceable (`999999`): `{"pincode":"999999","valid":true,"serviceable":false}`
  - Invalid format (`40002`): `{"pincode":"40002","valid":false,"serviceable":false}`
- **Important:** Does **not** return `city`. Use the shipment's existing `address.city` when calling `/address`.

### Write Endpoints (Accept `Idempotency-Key` header; return `200`)
Common response shape:
```json
{
  "awb": "...",
  "status": "REATTEMPT_SCHEDULED",
  "next_attempt": {"date": "2026-12-22", "slot": "morning"},
  "address": {"line1": "...", "landmark": "...", "city": "...", "pincode": "400021"},
  "payment_mode": "COD",
  "payment_link": null,
  "opted_out": false
}
```

| Endpoint | Request Body | Verified Outcome |
|---|---|---|
| `POST /v1/shipments/{awb}/reattempt` | `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note":"..."}` | `status="REATTEMPT_SCHEDULED"`, `next_attempt` set. Date must be `today..today+3` in **IST**, not Sunday. Replaying with same `Idempotency-Key` returns `200` and adds **no duplicate** timeline entry. |
| `POST /v1/shipments/{awb}/address` | `{"line1":"...","landmark":"...","city":"...","pincode":"..."}` | Updates `address`; appends `ADDRESS_UPDATED`. |
| `POST /v1/shipments/{awb}/payment-mode` | `{"mode":"prepaid"}` | Sets `payment_mode="PREPAID_PENDING"` (not `"prepaid"`) and returns `payment_link`; appends `PAYMENT_LINK_SENT`. |
| `POST /v1/shipments/{awb}/rto` | `{"reason":"..."}` | Sets `status="RTO_CONFIRMED"`, `next_attempt=null`. |
| `POST /v1/shipments/{awb}/opt-out` | `{}` | Sets `opted_out=true`; appends `CUSTOMER_OPTED_OUT`. |

### Utility Endpoints
- `POST /v1/webhooks` — Request: `{"url":"..."}` (for `ndr.created` events)
- `POST /v1/sandbox/ndr` — Request: `{"reason_code":"...","language":"...","customer_name":"..."}` → `201` NDR event object

---

## Ambiguous Write Recovery Protocol

Implemented in `app/tms/client.py` + `app/tms/reconcile.py`:

1. Generate deterministic `Idempotency-Key` from `sha256(tenant_key_hash + awb + action_type + canonical_payload)`.
2. Send `POST` with `Idempotency-Key`.
3. On `400/401/403/404/422`: raise typed exception immediately (no retry).
4. On `429`: penalize per-key rate limiter by `Retry-After` (supports seconds or HTTP-date), wait, retry with **same** key.
5. On timeout, transport error, or `5xx`: **never blindly repeat the POST**.
   - First call `GET /v1/shipments/{awb}` and check `is_write_applied(...)`.
   - If the write already landed (e.g., lost HTTP response after commit), return the reconciled response immediately — **zero duplicate write**.
   - Only if the write is not reflected do we retry `POST` with the **exact same `Idempotency-Key`**.
   - If still unconfirmed after `max_retries`, raise `TmsAmbiguousWriteError`.

---

## Unverified API Behaviors (Do Not Assume)

The following could not be triggered safely or confirmed from `GET /` alone:

1. Exact JSON body and whether `Retry-After` uses integer seconds or HTTP-date on live `429` responses (parser supports both).
2. Exact JSON body on live `5xx` errors (client safely falls back to truncated response text).
3. Exact `404` JSON body for unknown AWBs.
4. `POST /v1/webhooks` response schema, `ndr.created` webhook event payload structure, and whether a signing/HMAC header is included.
5. Whether `POST /v1/shipments/{awb}/address` rejects invalid/unserviceable pincodes server-side with `422` (we validate both format and `GET /v1/pincodes/{pincode}` beforehand).
6. Behavior when reusing an `Idempotency-Key` with a *different* request payload.
7. Exact timeline event name appended by `POST /v1/shipments/{awb}/rto` (only `status: "RTO_CONFIRMED"` was asserted directly on the write response).
8. `openapi.json` returns `401 Unauthorized` without credentials (docs are plain text at `/`).
