# 20-Minute Technical Walkthrough Outline — Dellivery NDR Rescue

## 1. The Original Delivery Failure Problem (2 min)
- **~18% of COD shipments** fail on the first attempt (NDR).
- Gurugram's 40-person manual desk calls from spreadsheets and reaches only **~35%**, often after couriers initiate RTO.
- Each RTO costs **₹150–₹200** in two-way freight (pilot dataset: 2,000 events, 100% COD, ₹199–₹1,649 across 10 brands and 10 cities).
- Goal: reach customers in their language, fix actionable failures safely, write back idempotently to TMS, and give ops full visibility + takeover.

## 2. Why a Rules-First Hybrid Architecture (3 min)
- Critical logistics rules must be **deterministic, auditable, fast, and cheap**:
  - IST re-attempt window (`today..today+3`, no Sundays) and strict slots (`morning|afternoon|evening`).
  - 6-digit pincode format check + live `GET /v1/pincodes/{pincode}` serviceability check.
  - Permanent `STOP` opt-out, zero unauthorized promises (refund/discount/compensation), confirmation gating.
- **Cost advantage:** rules-first achieves **300/300 (100.0%)** on the pilot pack at **₹0.00 actual LLM API cost** (illustrative channel cost ~₹0.67/rescued shipment vs. Ritu's ₹10 ceiling).
- Controlled PII-masked LLM fallback can be added later (`build_safe_llm_prompt`) strictly for unusual free-form turns without ever letting an LLM execute TMS calls directly.

## 3. How Customer Conversations Resolve NDRs (3 min)
- Supports **English, Hinglish, Hindi (Devanagari), and Tamil (native + Romanized)** with dynamic mid-conversation language switching and mixed-script address extraction (preserving Latin street/landmark names and ASCII digits).
- Five dedicated flows:
  1. `CUSTOMER_NOT_REACHABLE` / `FUTURE_DELIVERY_REQUESTED` → date + slot → confirm → `reattempt`.
  2. `ADDRESS_ISSUE` → remark-specific prompt → preserve valid fields across 3-turn pincode corrections → serviceability check → confirm → `address`.
  3. `COD_NOT_READY` → state COD amount → no discount bait → confirm → `payment-mode` (`PREPAID_PENDING`, payment link returned **only after verified TMS success**).
  4. `CUSTOMER_REFUSED` → handle "never ordered" calmly without arguing → confirm → `rto`.
- Edge cases: intent-aware `STOP` (handles `"stop bhejna band karo"`, ignores `"bus stop"` / `"stop wasting my time"`), polite close on abuse, off-topic redirect, **max 1 reminder** (`CHECK (reminder_count <= 1)`) then `NO_REPLY` / `NEEDS_HUMAN_REVIEW`.

## 4. Confirmation & Resilient TMS Write-Back (4 min)
- **Strict two-stage gate:** information collection (`AWAITING_CONFIRMATION`) is strictly separate from TMS execution (209/209 zero premature writes in eval).
- **M2 `TmsClient` resilience:**
  - Per-key sliding-window rate limiter (`28/min`, safely under `30/min` limit).
  - `Retry-After` parsing (seconds + HTTP-date) on `429`.
  - Exponential backoff with jitter on `5xx`/timeouts.
  - Deterministic `Idempotency-Key = sha256(tenant_hash:awb:action:canonical_payload)`.
  - **Lost-response recovery:** on timeout or `5xx`, **never blindly repeat POST** — reconcile first via `GET /v1/shipments/{awb}` (matching verified `PREPAID_PENDING`, `RTO_CONFIRMED`, `next_attempt`, `address`, `opted_out`); retry with the **exact same key** only if not yet applied.
- **M4 tracking:** `shipments` + append-only `shipment_timeline` deduplicated by `dedup_key`; failed TMS writes mark `NEEDS_HUMAN_REVIEW` and never claim success.

## 5. Human Takeover & Operations Console (3 min)
- Lightweight server-rendered **FastAPI + Jinja2 + HTMX** console (`/ops`) with dark-slate SaaS layout and live 10s auto-refresh.
- **Live DB-backed KPIs** (zero hardcoded values): Total NDRs, Contacted, Rescued, Rescue %, Avg Time to Resolve, Reattempts, Address Corrections, Prepaid Conversions, RTOs, Pending Human Review.
- **Functional takeover lifecycle:** `Flag for Review` → `Take Over` (`owner_mode=human`, bot returns `[]` immediately!) → `Operator Reply` (`sender=human_agent`) → `Release Back to Agent` (`owner_mode=bot`, bot resumes). Every step audited on `shipment_timeline`.
- Auth & CSRF: HMAC-signed `HttpOnly; SameSite=Lax` cookie + Basic Auth for `/api/shipments/*` + constant-time CSRF check on all `/ops/*` POSTs.

## 6. Safety & Brand Configuration (2 min)
- **PII & secret protection:** `tms_api_key` SHA-256 hashed & Fernet-encrypted at rest; structured JSON logs mask tokens, API keys, passwords, CSRF tokens, payment links, phones, names, and addresses.
- **Strict allowlist:** `ALLOWED_TMS_ACTIONS = {reattempt, address, payment_mode, rto, opt_out}` checked before proposal and execution.
- **G2 `BrandConfig`:** configures tone, supported languages, default language, and allowed actions across all 10 pilot brands + safe unknown-brand fallback; **immutably forbids** overriding `STOP`, confirmation gating, or no-promise rules.

## 7. What to Measure in Week 1 of a Pilot (1.5 min)
- **Funnel:** NDRs ingested → first-outreach latency (target ≤30 min) → reply rate → confirmation rate → verified write-back success rate.
- **Outcomes:** rescue %, re-attempt first-run success rate (target >70%), RTO rate vs. 31% baseline (target <24%), median time to resolve (target <2h).
- **Safety & reliability:** opt-out latency, `NEEDS_HUMAN_REVIEW` rate, ambiguous-write recovery count, `429`/`5xx` rates, cost per rescued shipment (target ≤₹10).
- **Language gaps:** phrases falling back to clarification prompts (drives targeted NLU or masked-LLM fallback improvements).

## 8. Remaining Work for Full Production Readiness (1.5 min)
- Alembic database migrations for versioned PostgreSQL schema evolution.
- Live WhatsApp Business API / BSP webhook + template approval integration (and bridging operator replies outbound).
- Background TMS poller + scheduled single-reminder timer worker (using PostgreSQL advisory locks / `SKIP LOCKED`).
- Multi-user RBAC, centralized secret manager, log retention policies, and optional controlled masked-LLM fallback for unseen free-form utterances.
