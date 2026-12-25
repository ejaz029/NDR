# Deployment Readiness Audit & Checklist

## 1. Readiness Audit Summary

| Check | Status | Notes |
|---|---|---|
| ASGI Entry Point | Ready | `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'` |
| PostgreSQL Driver & URL Normalization | Ready | `psycopg[binary]` declared in `pyproject.toml`; `normalize_database_url()` auto-converts `postgres://` and `postgresql://` to `postgresql+psycopg://` |
| SQLite Production Guard | Ready | `create_app()` fails closed with `RuntimeError` if `APP_ENV=production` and `DATABASE_URL` starts with `sqlite` |
| Production Auth & Encryption Guards | Ready | Fails closed if `APP_ENCRYPTION_KEY`, `OPS_SESSION_SECRET`, `OPS_BASIC_AUTH_USERNAME`, or `OPS_BASIC_AUTH_PASSWORD` is missing in production |
| HTTPS Cookie Security | Ready | `OPS_COOKIE_SECURE=true` in `render.yaml` (`HttpOnly; SameSite=Lax; Secure`) |
| Schema Initialization | Ready | `init_db(engine)` creates all tables safely on startup (Alembic deferred for post-pilot evolution) |
| Static Asset Serving | Ready | Mounted at `/static` (`app/static/ops.css`) |
| Health Probe | Ready | `GET /healthz` checks `SELECT 1` and returns generic `503` without leaking DB details |
| Evaluator Endpoints | Ready | `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` untouched & publicly reachable via per-request `tms_api_key` |
| Container & PaaS Manifests | Ready | `Dockerfile`, `.dockerignore`, `render.yaml`, `docker-compose.yml` added |
| TMS Sandbox Connectivity | Verified | Tested live against `https://d2fx6o52qv8n2b.cloudfront.net` |

## 2. Hosting Comparison

| Option | Persistent PostgreSQL | HTTPS | Free / Low-Cost | Verdict |
|---|---|---|---|---|
| **Render** (`render.yaml`) | Managed PostgreSQL included in blueprint | Automatic TLS | Free tier available (web spins down on idle; free Postgres expires after 30 days) | **Recommended** — single Blueprint deploys app + Postgres + health check + auto-generated secrets |
| **Railway** | Managed Postgres plugin | Automatic TLS | Trial / usage-based (~$5/mo) | Strong paid alternative (no idle spin-down) |
| **Fly.io** | Fly Postgres (or Neon) | Automatic TLS | Low-cost / small allowance | Good for Docker control; more CLI setup |

## 3. One-Click Render Deployment Steps (Missing Authorization Only)

No cloud hosting CLI or account token is currently connected in this environment. To deploy live:

1. Sign in to **Render** (https://dashboard.render.com) with GitHub.
2. Click **New → Blueprint** and select `https://github.com/ejaz029/NDR` (`main` branch).
3. Render automatically reads `render.yaml`, provisions **PostgreSQL (`ndr-rescue-db`)** and the **Docker web service (`dellivery-ndr-rescue`)**, and auto-generates `OPS_SESSION_SECRET`.
4. Fill in the 3 `sync: false` secrets prompted by Render:
   - `APP_ENCRYPTION_KEY`: generate locally with:
     `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
   - `OPS_BASIC_AUTH_USERNAME`: choose an operator username (e.g. `ops-admin`)
   - `OPS_BASIC_AUTH_PASSWORD`: choose a strong password
5. Deploy and verify `https://<your-app>.onrender.com/healthz` returns `{"status":"ok"}`.

## 4. Post-Deploy Verification Checklist

- [ ] `GET /healthz` → `200 {"status": "ok"}`
- [ ] `GET /ops` (unauthenticated) → `303 /ops/login`
- [ ] `GET /api/shipments` (unauthenticated) → `401`
- [ ] Sign in at `/ops/login` → loads `/ops` live KPI dashboard
- [ ] Create disposable TMS sandbox tenant (`POST /v1/sandbox/tenants`) and NDR (`POST /v1/sandbox/ndr`)
- [ ] `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` → returns `{conversation_id, messages:[{text}]}`
- [ ] `POST /api/eval/conversations/{id}/messages` (detail turn) → TMS still `NDR` (no premature write)
- [ ] `POST /api/eval/conversations/{id}/messages` (confirmation turn) → TMS updated & verified
- [ ] Verify `/ops/shipments/{awb}` shows PII-masked transcript, timeline, and updated `/ops` metrics
- [ ] Verify Take Over → bot returns `{"messages": []}` → Release → bot resumes
