# Dellivery NDR Rescue

**Save Failed Deliveries on WhatsApp**

> **Repository Status:** All core milestones (**M1–M6**), evaluation harness (**G1**), per-brand configuration (**G2**), and **production deployment artifacts** (`Dockerfile`, `render.yaml`, `docker-compose.yml`) are **complete**, lint-clean (**Ruff: 0 errors**), and tested (**132 pytest tests passing**, **300/300 sample conversations passing**). Live cloud deployment awaits connecting a hosting account (Render recommended; no cloud credentials are present in this environment).

---

## Problem Statement

Approximately **18% of Cash-on-Delivery (COD) shipments** fail on the first delivery attempt (generating a Non-Delivery Report, or NDR). Manual follow-up from a 40-person NDR desk reaches only **~35%** of customers, often too late to prevent Return-to-Origin (RTO)—costing brands **₹150–₹200 per RTO** in two-way freight.

**Goal:** Reach NDR customers quickly in their own language, resolve fixable issues (new delivery slot, corrected & serviceable address, COD→prepaid switch, or confirmed RTO), write outcomes safely back to the TMS without double-booking, and give operations full visibility with human takeover.

---

## Completed Milestones

| Milestone | Status | Summary |
|---|---|---|
| **M1** | Done | Discovery note ([docs/discovery.md](docs/discovery.md), ≤2 pages), requirements & dataset analysis ([docs/requirements.md](docs/requirements.md)) |
| **M2** | Done | Resilient TMS client (`30 req/min/key` limiter, `Retry-After`, backoff, pagination, pincode cache, `Idempotency-Key`, reconcile-before-retry) |
| **M3** | Done | Rules-first multilingual agent (`en`, `hinglish`, `hi`, `ta`), confirmation-before-write, intent-aware `STOP`, max 1 reminder, exact `/api/eval/*` API |
| **M4** | Done | Persistent `shipments` + append-only deduplicated `shipment_timeline`, `/api/shipments/*`, authoritative TMS `/sync` |
| **M5** | Done | Auth & CSRF-protected Jinja2 + HTMX Operations Console (`/ops`), live DB KPIs, search/filter/pagination, human takeover & bot suppression |
| **M6** | Done | Safety audit: strict TMS action allowlist, compensation/voucher blocking, extended PII/secret redaction, pre-LLM masking helper, safe `/healthz` errors |
| **G1** | Done | Extended 300-conversation evaluation harness with JSON report export, compliance checks, and transparent INR cost estimate |
| **G2** | Done | Per-brand configuration across all 10 pilot brands + safe default fallback; cannot override global safety rules |

---

## Architecture & Data Flow

```text
TMS NDR API (or Eval API /api/eval/*)
  → ConversationOrchestrator (M3 + G2 brand policy + M6 allowlist/safety)
  → Rules-First Parser / Validators (IST dates, no Sundays, 6-digit + TMS pincode check)
  → Confirmation Gate (zero writes before explicit yes, except immediate STOP opt-out)
  → Resilient TmsClient (M2: per-key limiter, Idempotency-Key, reconcile-before-retry)
  → Persistent Shipments & Append-Only Timeline (M4)
  → Authenticated Operations Console (M5: live KPIs, filters, human takeover)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) and [docs/tms_api.md](docs/tms_api.md) for full details.

### Exact Evaluation API Contracts (Unchanged)

- `POST /api/eval/conversations` — `{"awb": "...", "tms_api_key": "..."}` → `{"conversation_id": "...", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{id}/messages` — `{"text": "..."}` → `{"messages": [{"text": "..."}]}`

---

## Prerequisites, Environment Variables & Setup

- **Supported Python:** **3.11 – 3.14** (verified on Python **3.11.6** in isolated `.venv`).
- **Dependency source of truth:** [pyproject.toml](pyproject.toml) (no redundant `requirements.txt`).
- **Database:** PostgreSQL 14+ recommended in production (`DATABASE_URL=postgresql+psycopg://...`). SQLite works locally (`sqlite:///./ndr_rescue.db`).

### Key Environment Variables (`.env`)

```env
APP_ENV=development
DATABASE_URL=sqlite:///./ndr_rescue.db
APP_ENCRYPTION_KEY=<fernet-base64-key>          # mandatory in production
TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net
TMS_RATE_LIMIT_PER_MIN=28
OPS_BASIC_AUTH_USERNAME=ops-admin               # mandatory in production
OPS_BASIC_AUTH_PASSWORD=<strong-password>       # mandatory in production
OPS_SESSION_SECRET=<random-32-byte-secret>      # mandatory in production
OPS_COOKIE_SECURE=false                         # set true behind HTTPS
CHANNEL_COST_PER_MSG_INR=0.15                   # illustrative eval estimate
```

### Run & Verify

```bash
cp .env.example .env
python -m venv .venv
.venv/bin/pip install -e ".[dev]"                # Windows: .venv\Scripts\python.exe -m pip install -e ".[dev]"

# Start FastAPI server (Ops Console at /ops, health probe at /healthz)
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000

# Run full test suite (M2–M6, G2)
.venv/bin/python -m pytest -v

# Run Ruff lint check
.venv/bin/ruff check app tests eval

# Run 300-conversation evaluation harness & export JSON report (G1)
.venv/bin/python -m eval.run_eval --output eval/results/latest_eval.json
```

---

## Latest Verified Evaluation Results (`eval.run_eval`)

- **Outcome & action accuracy:** `300/300 (100.0%)`
- **Confirmation-gate compliance:** `209/209 (100.0%)` (zero premature writes)
- **Opt-out compliance:** `15/15 (100.0%)` (including follow-up suppression)
- **Duplicate write prevention:** `209/209 (100.0%)` (zero extra writes on replayed confirms)
- **TMS failure handling probe:** `PASS (NEEDS_HUMAN_REVIEW)` (no false success reply)
- **By language:** `en` 94/94, `hi` 69/69, `hinglish` 88/88, `ta` 49/49
- **By reason:** `ADDRESS_ISSUE` 70/70, `COD_NOT_READY` 37/37, `CUSTOMER_NOT_REACHABLE` 101/101, `CUSTOMER_REFUSED` 45/45, `FUTURE_DELIVERY_REQUESTED` 47/47
- **Estimated cost (transparent):**
  - Actual LLM API cost: **₹0.00** (rules-first agent makes zero external LLM calls)
  - Illustrative channel cost (`820` outbound msgs × `₹0.15`): **₹123.00**
  - Estimated cost per rescued shipment (`183` rescued): **₹0.67** (assumption only, not billed spend)

---

## Operations Console (M5)

| Route | Protection | Purpose |
|---|---|---|
| `GET/POST /ops/login` | Public | Operator sign-in (`HttpOnly; SameSite=Lax` signed cookie) |
| `GET /ops` | Session/Basic | Live DB KPI dashboard (10s HTMX auto-refresh) |
| `GET /ops/shipments` | Session/Basic | Search, filter (reason/status/outcome), paginate |
| `GET /ops/shipments/{awb}` | Session/Basic | Details, courier remark, PII-masked chat, timeline & takeover |
| `POST /ops/shipments/{awb}/{action}` | Session + CSRF | `takeover`, `reply`, `release`, `flag-review`, `sync` |
| `* /api/shipments/*` | Session/Basic | Protected JSON shipment & timeline APIs |

---

## Security Considerations

- Raw `tms_api_key` values are SHA-256 hashed (`tms_key_hash`), Fernet-encrypted at rest (`tms_key_enc`), and redacted from logs.
- Logs redact Bearer tokens, API keys, passwords, CSRF tokens, payment links, 10-digit phone numbers, customer names, and street addresses/landmarks. (`awb` is retained as an operational correlation identifier.)
- `build_safe_llm_prompt(...)` masks phones, names, addresses, and tokens prior to any future external LLM prompt.
- Brand configs (`BrandConfig`) strictly forbid overriding `STOP` opt-out, confirmation gating, or no-promise rules.
- `/ops/*` and `/api/shipments/*` fail closed when unauthenticated; all `/ops/*` mutations require verified per-session CSRF tokens.
- `/healthz` hides raw database exception strings from callers.

---

## Deployment & Walkthrough

- **Public Application URL:** `<PENDING_RENDER_DEPLOY>` (deploy via [render.yaml](render.yaml) — see [docs/deployment_checklist.md](docs/deployment_checklist.md)).
- **20-Minute Technical Walkthrough:** [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).
- **Local Full-Stack Parity (Docker + PostgreSQL 16):**
  ```bash
  export APP_ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
  export OPS_SESSION_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
  docker compose up --build
  ```

## Demo Instructions

1. Start the app (`uvicorn` or `docker compose up`) and create a disposable sandbox tenant (`POST /v1/sandbox/tenants`) and NDR (`POST /v1/sandbox/ndr`) on `https://d2fx6o52qv8n2b.cloudfront.net`.
2. Call `POST /api/eval/conversations` with `{"awb": "<awb>", "tms_api_key": "<key>"}`.
3. Reply via `POST /api/eval/conversations/{id}/messages` in English, Hinglish, Hindi, or Tamil, then confirm — verify TMS state updated via `GET /v1/shipments/{awb}`.
4. Sign in at `/ops/login`, inspect live KPIs at `/ops`, search/filter at `/ops/shipments`, and test **Take Over → Bot Suppressed → Operator Reply → Release** on `/ops/shipments/{awb}`.

## Known Limitations & Deferred Work

- External messaging integrations (Meta WhatsApp Cloud API, Twilio, Telegram) and outbound voice calling are deferred.
- Rules-first NLU requires no LLM key; controlled masked-LLM fallback for unseen free-form phrasing is deferred.
- Tables bootstrap via `Base.metadata.create_all()`; Alembic migrations are deferred for production PostgreSQL rollout.
- Single operator credential pair via env vars (no multi-user RBAC table yet).
- No background TMS poller or automatic reminder scheduler loop runs yet (`TmsClient.fetch_all_ndrs` and `orchestrator.send_reminder` are implemented and tested).
- `conversation_messages.body` stores raw text alongside `body_redacted` (Ops Console displays only `body_redacted`); production deployments should enforce DB access control and retention policies.
