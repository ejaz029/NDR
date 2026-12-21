# Contributing Guide

Thank you for contributing to **Dellivery NDR Rescue**. Keep changes small, understandable, tested, and safe for a 20-minute technical walkthrough.

---

## Development Principles

1. **No invented requirements.** Every change traces back to [docs/requirements.md](docs/requirements.md).
2. **Deterministic core, optional LLM edge.** Critical business rules (dates, slots, IST/no-Sunday, pincode serviceability, `STOP` opt-out, confirmation gating, promise prohibitions, TMS writes) must be deterministic and testable without an LLM.
3. **Never double-book TMS writes.** Always persist a stable `Idempotency-Key` before POSTing; on timeout/ambiguous response, verify state via `GET /v1/shipments/{awb}` and retry only with the same key.
4. **Respect real TMS limits.** Rate-limit per API key (≤30 req/min), honor `Retry-After`, backoff on transient `5xx` errors, and paginate fully.
5. **Never claim a test passed without running it.**

---

## Branching & Commit Conventions

- Default branch: `main` (keep it deployable and green).
- Create short-lived feature branches for Phase 2 work when collaborating (e.g., `feat/tms-client`, `fix/pincode-validation`).
- Follow **[Conventional Commits](https://www.conventionalcommits.org/)**:
  - `feat:` new functionality
  - `fix:` bug fix
  - `docs:` documentation only
  - `chore:` tooling, config, scaffolding, dependencies
  - `test:` adding or updating tests
  - `refactor:` behavior-preserving code changes
  - Optional scope in parentheses, e.g., `feat(tms): add per-key rate limiter`.

---

## Mandatory Pre-Commit Checklist

Before every commit:

1. Inspect the full staged diff (`git diff --cached`).
2. Confirm **no secrets or API keys** (`.env`, Bearer tokens, real `tms_api_key`, LLM keys) are staged.
3. Confirm **no customer datasets or raw PII** (`*.jsonl`, real phone numbers, customer addresses, raw transcripts) are staged.
4. Validate configuration/docs (TOML parses cleanly, Markdown links are accurate).
5. Run relevant automated checks once Phase 2 code exists:
   ```bash
   ruff check .
   pytest
   ```

---

## Security & Privacy Rules

- Copy `.env.example` to `.env` for local configuration; never commit `.env`.
- Never log raw `tms_api_key`, `Authorization` headers, unmasked 10-digit phone numbers, or full street addresses.
- Never send unmasked customer PII to any external LLM provider.
- Do not bypass `STOP` opt-outs or promise refunds, discounts, or free delivery in templates or prompts.
