# Dellivery NDR Rescue

**Save Failed Deliveries on WhatsApp**

> **Repository Status:** Phase 1 (Analysis), **M2 (Resilient TMS Integration Layer)**, **M3 (Multilingual NDR Conversation Agent + Exact Eval API)**, **M4 (Shipment Write-back, Append-Only Timeline & Tracking APIs)**, and **M5 (Operations Console with Auth, CSRF, Live Metrics & Human Takeover)** are **complete**, lint-clean (**Ruff: 0 errors**), and tested (**113 pytest tests passing**, **300/300 sample conversations passing**). Voice calling and external WhatsApp/Telegram channels have **not** started yet.

---

## Problem Statement

Approximately **18% of Cash-on-Delivery (COD) shipments** fail on the first delivery attempt (generating a Non-Delivery Report, or NDR). Manual follow-up from a 40-person NDR desk reaches only **~35%** of customers, often too late to prevent Return-to-Origin (RTO)—costing brands **₹150–₹200 per RTO** in two-way freight.

**Goal:** Reach NDR customers quickly in their own language, resolve fixable issues (new delivery slot, corrected & serviceable address, COD→prepaid switch, or confirmed RTO), write outcomes safely back to the TMS without double-booking, and give operations full visibility with human takeover.

---

## Challenge Objectives

| Area | Objective |
|---|---|
| **Discovery (`M1`)** | Concise discovery note ([docs/discovery.md](docs/discovery.md), ≤2 pages) covering users, process, metrics, scope, non-scope, and risks. |
| **TMS Resilience (`M2`)** | Respect `30 req/min/key` rate limit, `Retry-After` on `429`, exponential backoff on intermittent `500`s, paginated polling (`50/page`) + webhooks, pincode serviceability checks, stable `Idempotency-Key` writes, and lost-response recovery. |
| **Multilingual Agent (`M3`)** | Reason-specific conversations in **English, Hinglish, Hindi (Devanagari), and Tamil script**; collect & confirm slot / address+landmark+pincode / prepaid switch / RTO; max **1 reminder** before ops escalation; polite close on abuse; off-topic redirect. |
| **Write-Back & Timeline (`M4`)** | Confirmed write-backs for re-attempt, address update, payment mode, RTO, and opt-out; complete per-shipment timeline. |
| **Operations Console (`M5`)** | Live NDR list, filters, conversation + timeline view, human takeover, and KPIs (contacted, resolved, rescued %, median time to resolve, cost/rescued shipment). |
| **Safety & Compliance (`M6`)** | Mask PII before external LLM calls & logs; never promise refunds, discounts, or free delivery; permanent `STOP` opt-out. |
| **Good-to-Have (`G1–G4`)** | 300-sample evaluation harness, outcome accuracy reporting, cost-per-rescued-shipment ledger (target ≤ ₹10), brand-specific configurations. |

### Exact Evaluation API Contracts

The live evaluation harness interacts directly with two endpoints backed by the real TMS sandbox:

- `POST /api/eval/conversations` — Request: `{"awb": "...", "tms_api_key": "..."}` → Response: `{"conversation_id": "...", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{id}/messages` — Request: `{"text": "..."}` → Response: `{"messages": [{"text": "..."}]}`

---

## Operations Console (M5)

Configure operator credentials in `.env` before accessing `/ops` or `/api/shipments/*`:

```env
OPS_BASIC_AUTH_USERNAME=ops-admin
OPS_BASIC_AUTH_PASSWORD=replace-with-strong-password
OPS_SESSION_SECRET=replace-with-random-session-secret
OPS_COOKIE_SECURE=false  # set true behind HTTPS in production
```

| Route | Purpose |
|---|---|
| `GET /ops/login` · `POST /ops/login` | Operator sign-in (sets HMAC-signed `HttpOnly; SameSite=Lax` cookie) |
| `GET /ops` | Live KPI dashboard (auto-refreshes every 10s via HTMX; zero hardcoded metrics) |
| `GET /ops/shipments` | Searchable, filterable, paginated shipment table |
| `GET /ops/shipments/{awb}` | Shipment details, courier remark, PII-masked chat history, timeline & takeover controls |
| `POST /ops/shipments/{awb}/takeover` · `/reply` · `/release` · `/flag-review` · `/sync` | CSRF-protected operator workflow actions (all recorded on `shipment_timeline`) |
| `GET /api/shipments` · `/{awb}` · `/{awb}/conversations` · `POST /{awb}/sync` | Protected JSON APIs (accept Ops session cookie or HTTP Basic Auth) |

> **Security:** `/ops/*` and `/api/shipments/*` fail closed when unauthenticated. `/api/eval/*` evaluator contracts remain unchanged and authenticate per request using the caller's `tms_api_key`.

## Architecture & Stack

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full system design, database schema, state machine, TMS failure recovery flow, and security considerations.

- **Runtime:** Python 3.11+ · FastAPI · Pydantic v2
- **Database:** PostgreSQL · SQLAlchemy 2.x · Alembic
- **HTTP Client:** HTTPX (per-key rate limiter, `Retry-After`, exponential backoff, `MockTransport` tests)
- **Web UI:** Jinja2 + HTMX (Operations Console & WhatsApp-style customer chat)
- **Testing & Quality:** Pytest · Ruff

---

## Documentation

| Document | Purpose |
|---|---|
| [docs/discovery.md](docs/discovery.md) | ≤2-page discovery note (users, As-Is/To-Be, KPIs, scope, risks) |
| [docs/requirements.md](docs/requirements.md) | Complete requirement matrix, pilot dataset analysis, edge cases, and test traceability matrix |
| [ARCHITECTURE.md](ARCHITECTURE.md) | End-to-end architecture, DB schema, state machine, TMS recovery, eval API, Ops Console |
| [docs/tms_api.md](docs/tms_api.md) | Verified live TMS sandbox API schemas, recovery protocol, and unverified behaviors |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Branching, Conventional Commits, secret/PII checks, and engineering workflow |

---

## Project Layout

```text
app/
├── api/          # Evaluation API, webhook receiver, health endpoints
├── agent/        # Language detection, PII masking, safety, parser, state machine, orchestrator
├── core/         # Settings, DB session, PII-redacting logging
├── models/       # SQLAlchemy ORM models
├── schemas/      # Pydantic request/response contracts
├── services/     # Validators (IST dates/slots/pincodes), write-back outbox, timeline, reminders, metrics
├── templates/    # Jinja2 + HTMX templates (ops/ and chat/)
├── tms/          # Rate limiter, resilient HTTPX client, paginated poller
└── web/          # Ops console & WhatsApp-style web chat routes
docs/             # Discovery note and requirements/traceability matrix
eval/             # 300-sample evaluation harness (Phase 2)
tests/            # Pytest suite mapped to requirement IDs (Phase 2)
```

> **Datasets & Secrets Policy:** Pilot datasets (`ndr_events.jsonl`, `sample_conversations.jsonl`), raw client materials, and `.env` files are intentionally excluded from Git via `.gitignore`. Place them locally when running Phase 2 tests and the evaluation harness.

---

## Prerequisites & Supported Python Versions

- **Supported Python:** **3.11 – 3.14** (verified on Python **3.11.6** with clean `.venv`; `pyproject.toml` specifies `requires-python = ">=3.11"`).
- **Database:** PostgreSQL 14+ recommended for production (`DATABASE_URL=postgresql+psycopg://...`). SQLite works out of the box for local development and automated tests (`DATABASE_URL=sqlite:///./ndr_rescue.db`).
- **Dependency management:** `pyproject.toml` is the single source of truth (no redundant `requirements.txt`).

## Local Setup, Database & Running the App

```bash
# 1. Copy environment template and configure values (never commit .env)
cp .env.example .env

# 2. Generate a Fernet encryption key for persisted evaluator API keys
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Set APP_ENCRYPTION_KEY=<generated-key> in .env (mandatory in production)

# 3. Create an isolated virtual environment and install dependencies
python -m venv .venv
.venv/bin/pip install -e ".[dev]"   # Windows: .venv\Scripts\python.exe -m pip install -e ".[dev]"

# 4. Run the FastAPI server (creates tables automatically via init_db on startup)
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000

# 5. Run unit, agent flow, and evaluator API contract tests
.venv/bin/python -m pytest -v

# 6. Run Ruff lint check across app, tests, and eval
.venv/bin/ruff check app tests eval

# 7. Run the 300-sample conversation evaluation harness (requires local sample_conversations.jsonl)
.venv/bin/python -m eval.run_eval
```

> **Database Note:** Tables are currently initialized via SQLAlchemy `Base.metadata.create_all()` on app startup. Production Alembic migrations are planned for the next phase alongside PostgreSQL deployment.
> **Health Check:** `GET /healthz` verifies database connectivity and returns `{"status": "ok"}`.

## Implementation Roadmap (Phase 2)

1. **Scaffold & Database:** Core settings, PII-redacting logger, PostgreSQL schema, Alembic migrations, `/healthz`.
2. **Validators & Resilient TMS Client (`M2` — Done):** IST date/slot rules (no Sundays), pincode validation & TTL caching, per-key 30 req/min limiter, `Retry-After` backoff, `Idempotency-Key` + reconcile-before-retry recovery, paginated NDR retrieval.
3. **Conversation Agent Core:** Language detection, PII masking, safety interceptors (`STOP`, abuse, no-promise, redirect), rules-first multilingual parser, state machine, brand configs, optional masked-LLM fallback & cost ledger.
4. **Orchestrator, Outbox & Reminders:** Row-locked turn processing, confirmation-gated write-back, append-only timeline, single-reminder escalation worker.
5. **Evaluation API & Harness:** Exact `/api/eval/*` endpoints, webhook receiver, 300-sample eval harness, live TMS sandbox verification.
6. **Ops Console & Customer Chat:** Jinja2 + HTMX queue, filters, conversation/timeline detail, human takeover, KPI/cost dashboard, interactive WhatsApp-style web chat.
7. **Regression & Deployment:** Full Pytest suite, Docker/PostgreSQL verification, and final deployment readiness check.
