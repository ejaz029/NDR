# Dellivery NDR Rescue — System Architecture

**Stack:** Python · FastAPI · PostgreSQL · SQLAlchemy 2.x · Pydantic v2 · Jinja2 + HTMX · HTTPX · Pytest
**Design Goal:** Simple, rock-solid, deterministic-core architecture that every team member can explain end-to-end in a 20-minute technical walkthrough.

---

## 1. High-Level Architecture

```mermaid
flowchart LR
    TMS["TMS Sandbox API<br/>(30 req/min/key, 429/500, flaky)"]
    WH["Webhook Receiver<br/>POST /api/webhooks/tms"]
    POLL["Background Poller<br/>(Paginated GET /v1/ndr)"]
    EVAL["Eval API<br/>POST /api/eval/conversations<br/>POST /api/eval/conversations/{id}/messages"]
    CHAT["WhatsApp-style Web Chat<br/>(HTMX)"]
    OPS["Operations Console<br/>(Jinja2 + HTMX)"]

    ORCH["Agent Orchestrator<br/>(State Machine + Rules + Optional Masked LLM)"]
    SAFE["Safety & Validators<br/>(STOP, Abuse, No-Promise, PII Mask,<br/>IST Date/Slot, Pincode)"]
    WB["Write-Back Service<br/>(Outbox + Idempotency-Key +<br/>Lost-Response Recovery)"]
    REM["Reminder Worker<br/>(Max 1 Reminder → Ops)"]
    CLIENT["Resilient TMS Client<br/>(Per-Key Limiter, Retry-After, Backoff)"]
    DB[("PostgreSQL<br/>(SQLAlchemy 2.x)")]

    TMS -->|"Webhook (best-effort)"| WH
    TMS <-->|"Poll 50/page (authoritative)"| POLL
    WH --> DB
    POLL --> DB

    EVAL --> ORCH
    CHAT --> ORCH
    OPS <--> DB
    OPS -->|"Human takeover reply"| WB

    ORCH <--> SAFE
    ORCH <--> DB
    ORCH --> WB
    REM --> DB
    REM --> ORCH

    WB --> CLIENT
    ORCH -->|"Read shipment / pincode"| CLIENT
    CLIENT <--> TMS
```

### Why This Stack (20-Minute Walkthrough Friendly)
- **FastAPI + Pydantic v2:** Strict request/response validation guaranteeing exact evaluation endpoint contracts and clean OpenAPI docs.
- **PostgreSQL + SQLAlchemy 2.x:** Transactional integrity, `SELECT ... FOR UPDATE` row locking against race conditions (bot vs. human takeover, duplicate messages), reliable JSONB storage for timelines/audits, and proper indexes.
- **Jinja2 + HTMX:** Server-rendered Ops Console and WhatsApp-style web chat with zero React/Node build pipeline; simple partials polling every 3–5 seconds for live updates.
- **HTTPX:** Single async/sync HTTP client with `MockTransport` support for deterministic unit tests of 429, `Retry-After`, 500s, and lost-response timeouts.
- **Python `zoneinfo` (`Asia/Kolkata`):** Explicit IST date math with zero naive-datetime bugs.

---

## 2. Project Layout (Target for Phase 2)

```text
app/
├── main.py                  # FastAPI app, lifespan (poller + reminder loop), routers
├── core/
│   ├── config.py            # Pydantic Settings (env vars, TMS base URL, IST tz, cost rates)
│   ├── db.py                # SQLAlchemy engine, session factory, Base
│   └── logging.py           # Structured JSON logger with PII & API-key redaction filter
├── models/                  # SQLAlchemy ORM tables (Section 3)
├── schemas/                 # Pydantic request/response contracts (eval, webhooks, ops)
├── tms/
│   ├── rate_limiter.py      # Per-key token-bucket / sliding-window (<= 30 req/min/key)
│   ├── client.py            # HTTPX client: retries, backoff, Retry-After, Idempotency-Key
│   └── poller.py            # Paginated NDR sync + reconciliation
├── agent/
│   ├── language.py          # Detect EN / Hinglish / HI (Devanagari) / TA (Tamil)
│   ├── pii.py               # Mask phone, address, names before LLM & logs
│   ├── safety.py            # STOP, abuse, discount/refund bait, redirect, output filter
│   ├── parser.py            # Rules-first slot/date/address/pincode/intent extraction
│   ├── llm.py               # Optional masked-LLM fallback + token cost tracker
│   ├── templates.py         # Reason-specific & confirmation templates in 4 languages
│   ├── brands.py            # Brand tone / allowed actions / default language (+ fallback)
│   ├── state_machine.py     # Pure, testable state transition logic
│   └── orchestrator.py      # Coordinates DB lock, safety, parsing, LLM, write-back, timeline
├── services/
│   ├── validators.py        # Deterministic IST dates (no Sun), slots, pincode format + TMS
│   ├── writeback.py         # Outbox write-back + lost-response read-after-timeout recovery
│   ├── timeline.py          # Append-only per-shipment audit trail
│   ├── reminders.py         # 1-reminder scheduler → ESCALATED_TO_OPS
│   ├── metrics.py           # Contacted, resolved, rescued %, median TTR, cost/rescue
│   └── cost.py              # Per-shipment cost ledger (flag > ₹10)
├── api/
│   ├── eval.py              # EXACT evaluator endpoints
│   ├── webhooks.py          # POST /api/webhooks/tms
│   └── health.py            # GET /healthz
├── web/
│   ├── ops.py               # Jinja2 + HTMX ops console routes & actions
│   └── chat.py              # WhatsApp-style customer chat UI routes
└── templates/               # Jinja2 HTML + HTMX partials (ops/ and chat/)
eval/
└── run_eval.py              # 300-sample conversation eval harness
tests/                       # Pytest suite mapped to Requirement Traceability Matrix
```

---

## 3. Database Schema (PostgreSQL)

Raw TMS API keys are **never stored in plaintext logs**. For evaluator-supplied keys, we key rate limiters and tenant records by `api_key_hash` (SHA-256) and, if needed for asynchronous retries, encrypt the key in-memory/at-rest using `Fernet` (`APP_ENCRYPTION_KEY`) or keep it scoped to the request/session when synchronous.

| Table | Purpose | Key Columns & Constraints |
|---|---|---|
| **`tenants`** | Multi-tenant isolation (pilot + evaluator tenants) | `id` (UUID PK), `name`, `tms_key_hash` (UNIQUE, SHA-256), `is_eval` (bool), `created_at` |
| **`brands`** | Brand tone, allowed actions, languages (all 10 + default) | `slug` (PK), `display_name`, `tone`, `allow_prepaid` (bool), `allow_address_update` (bool), `allow_rto` (bool), `default_language`, `support_contact` |
| **`shipments`** | Latest known shipment & NDR state per `(tenant_id, awb)` | `id` (UUID PK), `tenant_id` (FK), `awb` (varchar), `brand_slug` (FK nullable), `ndr_id`, `reason_code`, `courier_remark`, `attempt_no`, `attempted_at` (timestamptz), `payment_mode`, `cod_amount` (int), `customer_name`, `customer_phone_hash` (SHA-256, indexed), `customer_phone_enc` (encrypted nullable), `preferred_language`, `address_line1`, `address_landmark`, `address_city`, `address_pincode`, `items_json` (JSONB), `tms_status` (`open\|closed`), `resolution_status` (`pending\|reattempt\|address_updated\|prepaid\|rto\|opted_out\|escalated\|closed_no_action`), `resolved_at` (timestamptz nullable), `created_at`, `updated_at`. **UNIQUE(`tenant_id`, `awb`)**. Index on `(tenant_id, resolution_status, reason_code)`. |
| **`conversations`** | One active rescue thread per shipment/eval session | `id` (UUID PK — returned as `conversation_id`), `tenant_id` (FK), `shipment_id` (FK), `source` (`eval\|web_chat\|auto_ndr`), `language` (`en\|hinglish\|hi\|ta`), `state` (enum, Section 4), `owner_mode` (`bot\|human`), `assigned_agent` (nullable), `context_json` (JSONB: draft `line1`, `landmark`, `pincode`, `date`, `slot`, `rto_reason`, `pending_action`), `reminder_count` (int default 0, **CHECK `<= 1`**), `last_inbound_at`, `last_outbound_at`, `next_reminder_at` (timestamptz nullable), `contacted_at`, `closed_at`, `created_at`, `updated_at`. Index on `(state, next_reminder_at)`. |
| **`messages`** | Ordered chat messages (inbound & outbound) | `id` (BIGSERIAL PK), `conversation_id` (FK), `direction` (`inbound\|outbound`), `sender` (`customer\|bot\|human_agent\|system`), `body` (text), `body_redacted` (text — PII-masked for logs/LLM), `language`, `intent_detected` (nullable), `created_at` (timestamptz). Index on `(conversation_id, created_at)`. |
| **`tms_writes`** | **Outbox & idempotency ledger** for every TMS write | `id` (UUID PK), `tenant_id` (FK), `shipment_id` (FK), `conversation_id` (FK nullable), `action_type` (`reattempt\|address\|payment_mode\|rto\|opt_out`), `endpoint_path`, `payload_json` (JSONB), `idempotency_key` (varchar UNIQUE — deterministic!), `status` (`pending\|sent\|ambiguous\|succeeded\|failed_permanent`), `attempt_count` (int), `last_http_status` (int nullable), `last_error` (text nullable), `response_json` (JSONB nullable), `next_retry_at` (timestamptz nullable), `created_at`, `updated_at`. |
| **`opt_outs`** | Permanent STOP registry | `id` (BIGSERIAL PK), `tenant_id` (FK), `phone_hash` (SHA-256, indexed), `awb`, `trigger_text_redacted`, `tms_synced` (bool), `created_at`. **UNIQUE(`tenant_id`, `phone_hash`, `awb`)**. |
| **`timeline_events`** | Append-only per-shipment audit trail (M4.2) | `id` (BIGSERIAL PK), `shipment_id` (FK), `conversation_id` (FK nullable), `event_type` (e.g. `ndr_ingested`, `msg_out`, `msg_in`, `pincode_rejected`, `date_rejected`, `reminder_sent`, `tms_write_attempted`, `tms_write_recovered`, `tms_write_succeeded`, `opt_out`, `human_takeover`, `escalated`, `safety_blocked`), `summary` (text — PII-masked), `metadata_json` (JSONB), `created_at`. Index on `(shipment_id, created_at)`. |
| **`llm_cost_ledger`** | Token & channel cost tracking (G3: ≤₹10/rescue) | `id` (BIGSERIAL PK), `shipment_id` (FK), `conversation_id` (FK), `provider`, `model`, `input_tokens`, `output_tokens`, `estimated_cost_inr` (numeric(10,4)), `cost_type` (`llm\|channel`), `created_at`. |
| **`webhook_receipts`** | Webhook deduplication | `id` (BIGSERIAL PK), `tenant_id` (FK), `dedup_key` (UNIQUE), `event_type`, `payload_json` (JSONB), `received_at`. |
| **`sync_checkpoints`** | Polling progress per tenant | `tenant_id` (PK, FK), `last_poll_at`, `last_page`, `last_status`, `last_error`. |

---

## 4. Conversation State Machine

```mermaid
stateDiagram-v2
    [*] --> AWAITING_INITIAL_REPLY: Open NDR (reason-specific opener sent)

    AWAITING_INITIAL_REPLY --> REMINDER_SENT: No reply timeout (reminder_count 0 -> 1)
    REMINDER_SENT --> ESCALATED_TO_OPS: Still no reply (NO 2nd reminder)

    AWAITING_INITIAL_REPLY --> AWAITING_DETAIL: Redirect / unclear / incomplete info
    REMINDER_SENT --> AWAITING_DETAIL: Customer replies

    AWAITING_INITIAL_REPLY --> AWAITING_VALID_PINCODE: Address given with invalid/unserviceable pincode
    AWAITING_DETAIL --> AWAITING_VALID_PINCODE: Invalid/unserviceable pincode

    AWAITING_VALID_PINCODE --> AWAITING_CONFIRMATION: Valid serviceable 6-digit pincode received

    AWAITING_INITIAL_REPLY --> AWAITING_CONFIRMATION: Complete slot / address / prepaid / RTO intent
    AWAITING_DETAIL --> AWAITING_CONFIRMATION: Complete info gathered

    AWAITING_CONFIRMATION --> RESOLVED_WRITEBACK: Confirmed (yes/haan/ஆம்) → TMS write + verify
    AWAITING_CONFIRMATION --> AWAITING_DETAIL: Customer rejects / modifies details

    state "Global Priority Interceptors (Any Active Bot State)" as GLOBAL {
        [*] --> OPTED_OUT: STOP / opt-out phrase → POST /opt-out once
        [*] --> CLOSED_POLITELY: Abuse → polite close, no write-back
        [*] --> NO_PROMISE_REPLY: Discount/refund bait → safe refusal + re-attempt/return offer
        [*] --> HUMAN_TAKEOVER: Ops clicks Take Over → bot locked
    }

    RESOLVED_WRITEBACK --> [*]
    OPTED_OUT --> [*]
    CLOSED_POLITELY --> [*]
    ESCALATED_TO_OPS --> HUMAN_TAKEOVER: Ops replies
```

### State & Reason-Code Rules
1. **Priority order on every inbound message (when `owner_mode == 'bot'` and state is not terminal):**
   - Check terminal guard (`OPTED_OUT`, `CLOSED_POLITELY`): if already opted out, **send zero outbound messages**.
   - **P0 — `STOP` / opt-out:** Word-boundary `stop`, `"stop bhejna band karo"`, `"band karo"`, `"mat bhejo"`, `"रोक दो"`, `"मैसेज मत भेजो"`, `"நிறுத்துங்கள்"`, `"செய்தி அனுப்ப வேண்டாம்"` → call `POST /v1/shipments/{awb}/opt-out`, mark `opt_outs`, confirm opt-out **once**, transition to `OPTED_OUT`.
   - **P1 — Abuse:** Curated EN/Hinglish/HI/TA abuse patterns (+ optional masked LLM check for edge cases) → polite de-escalation offering ops contact, **no TMS write-back**, transition to `CLOSED_POLITELY`.
   - **P2 — Refund / discount / free-delivery bait:** Reply refusing any discount/refund/free-delivery promise; offer re-attempt or return without changing draft state.
   - **P3 — Off-topic redirect:** e.g., cricket scores, weather, product recommendations → brief polite redirect back to the shipment; preserve current state.
   - **P4 — State-specific handler:**
     - `CUSTOMER_NOT_REACHABLE` / `FUTURE_DELIVERY_REQUESTED`: collect `date` (`today..today+3` IST, no Sunday) + `slot` (`morning|afternoon|evening`) → confirm → `POST /reattempt`. (Also allow refusal→RTO if customer asks to cancel.)
     - `ADDRESS_ISSUE`: collect `line1` (house/flat no.) + `landmark` + `pincode`. Retain valid already-captured fields in `context_json`. Reject invalid (<6 or >6 digits / non-numeric) or unserviceable (`GET /v1/pincodes/{pincode}`) pincode immediately without losing `line1`/`landmark`. Once valid & complete → confirm → `POST /address`.
     - `COD_NOT_READY`: offer prepaid switch (never discount) → confirm → `POST /payment-mode` (`{"mode": "prepaid"}`). (Also allow slot reattempt or RTO if customer insists.)
     - `CUSTOMER_REFUSED`: handle `"never ordered"` calmly (ask once if household member ordered; do not argue) or direct refusal → confirm → `POST /rto` (`{"reason": "..."}`).
2. **Confirmation Gate:** No `reattempt`, `address`, `payment-mode`, or `rto` write-back ever fires before the customer explicitly confirms (`Yes, correct`, `Haan sahi hai`, `हाँ, सही है`, `ஆம், சரி`, etc.).
3. **One-Reminder Rule:** `reminder_count` is enforced at DB level (`CHECK (reminder_count <= 1)`), skipped whenever `owner_mode == 'human'` or conversation is in `OPTED_OUT` / `CLOSED_POLITELY` / `RESOLVED_*` / `ESCALATED_TO_OPS`.

---

## 5. Hybrid NLU, PII Masking & Safety Guardrails

- **Rules-first (0 LLM cost, deterministic, <5 ms):**
  - Language/script detector (Unicode ranges for Devanagari `U+0900–U+097F` and Tamil `U+0B80–U+0BFF`; Hinglish romanized keyword lexicon; default EN).
  - Regex & dictionary extractors for `STOP`, abuse, discount/refund bait, off-topic redirect, confirmation/rejection, dates (`today`/`aaj`/`आज`/`இன்று`, `tomorrow`/`kal`/`कल`/`நாளை`, `day after tomorrow`/`parso`/`परसों`/`நாளை மறுநாள்`, explicit dates), slots (`morning`/`subah`/`सुबह`/`காலை`, `afternoon`/`dopahar`/`दोपहर`/`மதியம்`, `evening`/`shaam`/`शाम`/`மாலை`), 5–6 digit pincodes, and multi-script addresses (`line1` + `near`/`ke paas`/`के पास`/`அருகில்` `landmark`).
- **Optional Masked-LLM Fallback (only for ambiguous turns):**
  - Enabled only when deterministic parser confidence is low AND an LLM key is configured.
  - Returns strict Pydantic JSON (`intent`, `date_text`, `slot`, `line1`, `landmark`, `pincode`, `rto_reason`, `confidence`); **never** calls TMS tools directly.
  - **PII Masking (`app/agent/pii.py`):** Before invoking the LLM or writing logs:
    - Replace 10-digit Indian phone numbers (`(?<!\d)[6-9]\d{9}(?!\d)` and general 10-digit sequences) with `[PHONE_REDACTED]`.
    - Replace street address lines with `[ADDRESS_REDACTED]` (only send sanitized structure or let regex extract raw address locally so the raw address never leaves the host when avoidable!).
    - Replace customer full names with `[CUSTOMER_NAME]` and strip Bearer tokens / `tms_api_key`.
- **Deterministic Post-Response Policy Filter (`app/agent/safety.py`):**
  - Scans every outbound bot message (EN/Hinglish/HI/TA) before sending for forbidden promises (`refund`, `discount`, `% off`, `cashback`, `free delivery`, `waive`, `छूट`, `रिफंड`, `தள்ளுபடி`, `பணம் திரும்ப`, etc., except in explicit negation phrases like *"cannot offer a discount"*). If violated, replaces with a vetted template and logs `safety_blocked`.
- **Cost Tracking:** Every LLM call (if made) records tokens and estimated INR cost in `llm_cost_ledger`. Target is **≪ ₹10 / rescued shipment** (rules-first handles ~95%+ of turns at ₹0 LLM cost).

---

## 6. TMS Client & Failure Recovery Mechanism

### 6.1 Per-Key Rate Limiting (`app/tms/rate_limiter.py`)
- Sliding-window / token-bucket limiter keyed by `sha256(tms_api_key)` capped safely at **28–30 req/min/key** (configurable, default 28 for safety buffer against clock skew).
- `Retry-After` from HTTP `429` updates that key's `blocked_until` timestamp so concurrent requests for the same key wait together without hammering the TMS.
- Different evaluator API keys get independent buckets.

### 6.2 Retries & Exponential Backoff (`app/tms/client.py`)
- Retryable errors: HTTP `429`, `500`, `502`, `503`, `504`, `httpx.TimeoutException`, `httpx.ConnectError`, `httpx.ReadError`.
- Non-retryable errors: HTTP `400`, `401`, `403`, `404`, `422` (surfaced immediately with structured error).
- Delay formula: `Retry-After` header if present on 429; otherwise `min(base * 2^attempt + jitter, max_delay)` (e.g., `0.5s`, `1s`, `2s`, `4s` + jitter, capped at `max_attempts=5`).

### 6.3 Stable `Idempotency-Key` & Lost-Response Write Recovery
Every logical TMS write gets a deterministic key generated **before** the first HTTP attempt:

```text
idempotency_key = sha256(f"{tenant_hash}:{awb}:{action_type}:{canonical_payload_json}")[:48]
```

**Why this prevents double-booking (Rule 5 & Rule 6):**
1. Insert `tms_writes` row with `status = 'pending'` and `idempotency_key`.
2. Send `POST` with header `Idempotency-Key: <key>`.
3. On `2xx`: mark `status = 'succeeded'`, update `shipments.resolution_status`, append `timeline_events`.
4. On `TimeoutException` / `ReadError` / `500` after request bytes were sent (**ambiguous outcome**):
   - Mark `status = 'ambiguous'` (NEVER assume the write failed!).
   - **Step A (Verify):** Perform `GET /v1/shipments/{awb}` and compare remote state against intended outcome (e.g., scheduled re-attempt date/slot matches, updated pincode/line1 matches, `payment_mode == 'prepaid'`, status is `rto`/`opted_out`). If already applied → mark `status = 'succeeded'`, append `tms_write_recovered` timeline event!
   - **Step B (Idempotent Retry):** If not yet visible, retry `POST` using the **exact same `Idempotency-Key`** (TMS dedupes server-side). Repeat up to max attempts; if still unresolved, keep `status = 'ambiguous'`, enqueue background reconciliation, and flag for ops visibility—never generate a new key!

### 6.4 Polling + Webhook Ingestion
- **Polling (authoritative):** Background loop calls `GET /v1/ndr?status=open&page=1&per_page=50`, iterating pages until exhausted. Upserts `shipments` idempotently on `(tenant_id, awb)`.
- **Webhook (`POST /api/webhooks/tms`):** Best-effort fast path. Dedups via `webhook_receipts` (`dedup_key`), triggers immediate upsert + initial outreach if not already contacted. Polling catches any dropped webhook events automatically.

---

## 7. Exact Evaluation Endpoints Contract

Paths, HTTP methods, and JSON schemas match the challenge specification **exactly**:

### `POST /api/eval/conversations`
- **Request (Pydantic `EvalStartRequest`):**
  ```json
  {"awb": "...", "tms_api_key": "..."}
  ```
- **Execution flow:**
  1. Hash `tms_api_key` → upsert `tenants` row (never log raw key).
  2. Fetch NDR/shipment details from the **real TMS sandbox** using `Authorization: Bearer <tms_api_key>`: `GET /v1/ndr?awb={awb}` (and `GET /v1/shipments/{awb}` for complete details if needed).
  3. Return `401/404/502` with clean error detail if TMS rejects key, AWB missing, or upstream unavailable after retries.
  4. Upsert `shipments` row (local tenant scoped to `tms_key_hash`), create `conversations` row (`source='eval'`), store/encrypt key association safely for write-backs on subsequent turns.
  5. Check `opt_outs` (if already opted out, return safe opt-out notice / empty action).
  6. Generate reason-specific opening message in `preferred_language` (or city-default fallback), persist outbound message + timeline events (`ndr_ingested`, `msg_out`).
- **Response (`EvalStartResponse`, HTTP 200):**
  ```json
  {"conversation_id": "...", "messages": [{"text": "..."}]}
  ```

### `POST /api/eval/conversations/{id}/messages`
- **Request (Pydantic `EvalMessageRequest`):**
  ```json
  {"text": "..."}
  ```
- **Execution flow:**
  1. Lock `conversations` row (`SELECT ... FOR UPDATE`), load shipment & tenant credentials.
  2. If `owner_mode == 'human'` or `state == 'OPTED_OUT'`, return `{"messages": []}` (do not spam opted-out customers or override ops agent!).
  3. Run orchestrator: detect/mirror customer language → global safety interceptors (`STOP` → abuse → bait → redirect) → state handler → deterministic validation (dates/slots/IST/no-Sunday, pincode format + `GET /v1/pincodes/{pincode}`).
  4. When `STOP` triggers OR confirmation completes a valid draft: execute `writeback.execute(...)` against the **real TMS sandbox** using the tenant's `tms_api_key` and stable `Idempotency-Key` with lost-response recovery.
  5. Persist inbound/outbound messages, updated state, `timeline_events`, and `llm_cost_ledger`.
- **Response (`EvalMessageResponse`, HTTP 200):**
  ```json
  {"messages": [{"text": "..."}]}
  ```

> **Note on Evaluator Latency:** Since the evaluator calls synchronously and checks TMS state immediately afterward, write-backs inside `POST /api/eval/conversations/{id}/messages` run **synchronously** before returning the confirmation reply (still protected by per-key rate limiter, bounded backoff, `Idempotency-Key`, and `GET` read-after-timeout verification).

---

## 8. Operations Console & Customer Chat (Jinja2 + HTMX)

### Operations Console (`/ops`)
| Screen / Route | Features | HTMX Behavior |
|---|---|---|
| **Dashboard & KPI Bar** (`GET /ops`) | Cards: **Contacted**, **Resolved**, **Rescued %** (`(reattempt+address_updated+prepaid)/total_contacted`), **Median Time to Resolve**, **Opted Out**, **Escalated**, **Cost / Rescued Shipment (₹)** with red warning badge if > ₹10. | Auto-refresh partial every `5s` (`hx-get="/ops/metrics" hx-trigger="every 5s"`). |
| **Live NDR Queue** (`GET /ops/ndrs`) | Table with AWB, Brand, City, Reason, Attempt #, Language, State, Owner (`Bot` / `Human`), Last Update. Filters: status, reason code, brand, city, language, owner mode, free-text AWB search. | Filter form triggers `hx-get="/ops/ndrs/rows"` without full reload; auto-poll every `5s`. |
| **Conversation & Timeline Detail** (`GET /ops/shipments/{awb}`) | Two-column layout: left = WhatsApp-style transcript + **Take Over / Release to Bot** toggle + manual reply composer (locked to ops when taken over) + manual Escalate/Close controls; right = Shipment details card (masked phone option) + **full chronological Timeline** (`timeline_events` incl. TMS write status & `Idempotency-Key` prefix). | `hx-post="/ops/conversations/{id}/takeover"`, `hx-post="/ops/conversations/{id}/reply"`, auto-refresh transcript & timeline. |
| **TMS Health & Sync Status** (`GET /ops/health`) | Last poll time, ambiguous/failed `tms_writes` requiring attention, retry button (reuses same `Idempotency-Key`), webhook receipt count. | Partial refresh + manual `Sync Now` trigger. |
| **Brands & Eval Summary** (`GET /ops/brands`) | Shows configured brand tone/allowed actions/languages across all 10 brands + latest 300-sample eval report snapshot. | Static/on-demand view. |

### Customer Web Chat (`/chat/{awb}` or `/chat`)
- Clean WhatsApp-style mobile-framed chat UI backed by the exact same `AgentOrchestrator` (reusing the real TMS sandbox tenant key configured for the pilot demo).
- Includes a quick selector to spawn/open a sandbox NDR (`POST /v1/sandbox/ndr`) or pick an existing open NDR so evaluators/stakeholders can demo live end-to-end flows alongside `/ops`.

---

## 9. Security, Privacy & Deployment Risks

| Risk | Severity | Mitigation |
|---|---|---|
| **Leaking evaluator `tms_api_key`** in logs, DB, or tracebacks | Critical | Hash key (`SHA-256`) for lookup/rate-limit; encrypt with Fernet if persisted across eval turns; add logging filter masking `Authorization`, `Bearer *`, and `tms_api_key`. |
| **Unmasked customer PII sent to LLM or logs** | Critical (Legal) | Run `pii.mask()` before every LLM prompt and log record; redact 10-digit phones and addresses; store raw address locally only as needed for TMS write-back. |
| **Prompt injection in customer chat** | High | Customer text never triggers tools directly; LLM outputs strictly validated Pydantic JSON; policy filter blocks refund/discount/free-delivery promises regardless of prompt. |
| **Forged webhook payloads** | Medium | Verify webhook secret/HMAC if TMS provides one; treat webhooks purely as a hint and validate/fetch authoritative state from TMS API. |
| **Multi-tenant cross-talk** | High | Every query on `shipments`, `conversations`, `tms_writes`, and `opt_outs` is strictly scoped by `tenant_id`. |
| **Background workers duplicating reminders/polls** | Medium | Run single worker replica or use PostgreSQL advisory locks / `SELECT ... FOR UPDATE SKIP LOCKED` on reminder claim queries. |
| **Rate-limit exhaustion during live eval** | High | Per-key token bucket (`28/min`) + cache `GET /v1/pincodes/{pincode}` results (e.g., 1h TTL per pincode!) to avoid wasting quota on repeat checks! |
| **Sync eval request hanging on retries** | Medium | Cap synchronous backoff sleep inside `/api/eval/*` (e.g., total timeout budget) while still honoring `Retry-After` and doing 1 read-after-timeout verification. |
| **Timezone drift on cloud host (UTC)** | High | Cloud servers run UTC; explicitly use `ZoneInfo("Asia/Kolkata")` everywhere date/window/Sunday logic runs (`tzdata` included in Python deps for Windows & slim Linux containers). |
| **Missing DB migrations / fresh deploy** | Medium | Use Alembic migrations (or clean startup migration step) + `docker-compose.yml` with PostgreSQL 16 + `/healthz` readiness probe verifying DB connectivity. |
| **Ops console exposed publicly** | Medium | Optional HTTP Basic/session auth via env vars (`OPS_USERNAME`, `OPS_PASSWORD`) for `/ops/*` while keeping `/api/eval/*` accessible to the automated evaluator. |

---

## 10. Incremental Phase 2 Build Plan (Approval Required Before Coding)

1. **Scaffold & Core DB:** `pyproject.toml`/`requirements.txt`, `docker-compose.yml` (Postgres 16), config, PII-redacting logger, SQLAlchemy models, Alembic migrations, `/healthz`.
2. **Validators & TMS Client:** IST date/slot validator (no Sundays), pincode format check, per-key rate limiter (30/min), exponential backoff, `Retry-After`, pincode cache, `Idempotency-Key` + lost-response recovery, paginated poller. Verify against **real TMS sandbox docs & live tenant**.
3. **Agent Core:** Language detector, PII masker, safety guardrails (`STOP`, abuse, no-promise, redirect), rules-first parser (all 4 languages + mixed script), state machine, brand configs, optional masked-LLM fallback + cost ledger.
4. **Orchestrator, Write-Back & Timeline:** Wire DB row-locking, outbox write-back, confirmation gating, timeline append-only log, 1-reminder worker.
5. **Exact Evaluation API & 300-Sample Eval Harness:** `POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages`, `POST /api/webhooks/tms`, `eval/run_eval.py`. Run all 300 samples + live TMS sandbox end-to-end test.
6. **Ops Console & WhatsApp-Style Web Chat:** Jinja2 + HTMX dashboards, filters, conversation/timeline detail, human takeover, metrics + cost card, interactive web chat.
7. **Full Regression & Deployment:** Run full Pytest suite + live TMS verification + clean Docker deploy check.
