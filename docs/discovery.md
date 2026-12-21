# Dellivery NDR Rescue — Discovery Note

**Client:** Dellivery (Head of Last-Mile Operations: Ritu Malhotra)
**Engagement:** India AI Open — Round 2 FDE Pilot (5-day build, 4-week pilot target)
**Date:** 2026-12-21

---

## 1. Problem & Opportunity

Approximately **18% of Cash-on-Delivery (COD) shipments** fail on their first delivery attempt and generate a Non-Delivery Report (NDR). Dellivery's 40-person Gurugram NDR desk calls customers manually from spreadsheets, reaching only **~35%** of customers—frequently after couriers have already initiated Return-to-Origin (RTO). Each RTO costs brand partners **₹150–₹200** in two-way freight, driving brand churn.

In the 2,000-event pilot dataset (`ndr_events.jsonl`), **100% of NDRs are COD** (₹199–₹1,649; 1 item/shipment across 10 brands and 10 cities). The top failure reasons are `CUSTOMER_NOT_REACHABLE` (37.85%), `ADDRESS_ISSUE` (23.10%), `FUTURE_DELIVERY_REQUESTED` (13.50%), `CUSTOMER_REFUSED` (13.30%), and `COD_NOT_READY` (12.25%).

---

## 2. Users & Stakeholders

| Stakeholder | Role | Primary Need |
|---|---|---|
| **Ritu Malhotra** | Head of Last-Mile Ops (Sponsor) | Cut pilot RTO rate (<24%), track rescue metrics & cost/rescued shipment (≤₹10), protect brand trust. |
| **Fatima & NDR Desk (40 agents)** | Operations Lead & Desk Agents | Unified queue of live conversations, handle escalations/no-replies, instant human takeover. |
| **Karan** | TMS Engineer | Safe integration within 30 req/min/key, idempotent writes (no double-booked runs), pincode validation, polling + webhooks. |
| **End Customers** | Buyers across 10 Indian cities | Fast, respectful chat in their language (English, Hindi, Hinglish, Tamil) to fix delivery without spam. |
| **Brand Partners (10 pilot brands)** | D2C shippers | Lower RTO, strict no-unauthorized-discount/refund policy, brand-appropriate tone. |
| **Legal / Compliance** | Governance | No unmasked phone/address in third-party LLM logs; immediate, permanent `STOP` opt-out. |

---

## 3. Current vs. Target Process

- **As-Is (Manual):** Failed attempt → spreadsheet export → delayed outbound phone calls by Gurugram desk (~35% reach) → manual notes → courier often triggers RTO before updates arrive; occasional ad-hoc promises (e.g., past 10% discount billed back to Dellivery) and duplicate reschedules from un-idempotent retries.
- **To-Be (Automated NDR Rescue):**
  1. **Ingest:** Poll paginated TMS NDR feed (`50/page`) plus webhook listener (webhooks drop events, so polling is primary).
  2. **Engage:** Initiate reason-specific chat within 30 minutes in the customer's language (EN / Hinglish / HI / TA), dynamically adapting when the customer switches language or script.
  3. **Resolve & Confirm:** Collect structured outcome (re-attempt slot in `today..today+3` IST excluding Sundays; validated address + landmark + serviceable 6-digit pincode; COD→prepaid switch; confirmed RTO), confirm with customer, then write back idempotently to TMS.
  4. **Guardrail & Escalate:** Enforce permanent `STOP` opt-out, polite close on abuse, strict no-promise guardrails on discount/refund bait, off-topic redirect, and **one reminder** before handing non-responders to Fatima's desk.
  5. **Operate:** Ops console displays live NDR queue, full per-shipment timeline, conversation transcripts, human takeover, and KPIs including cost per rescued shipment.

---

## 4. Success Metrics

| Horizon | Metric | Baseline | Target |
|---|---|---|---|
| **Pilot (4 weeks)** | RTO rate on pilot brands | 31% | **< 24%** |
| **Pilot (4 weeks)** | Re-attempt success rate | — | **> 70%** |
| **Pilot (4 weeks)** | Median time to resolve | — | **< 2 hours** |
| **Operational SLA** | First customer outreach latency | Manual/late | **≤ 30 minutes** from NDR |
| **Finance (Friday Demo)** | Cost per rescued shipment | — | **≤ ₹10** (else requires finance narrative) |
| **Friday Demo Console** | Live metrics visibility | Spreadsheet | Contacted, resolved, rescued %, median time to resolve, cost/rescue |
| **Eval Quality** | Gold outcome accuracy (300 samples) | — | Tracked via automated eval harness |

---

## 5. Scope & Non-Scope

**In-Scope (Pilot / Evaluation):**
- TMS sandbox integration with rate limiting (30 req/min/key), retries, exponential backoff, `Retry-After`, pagination, `Idempotency-Key`, and lost-response write recovery.
- Webhook receiver + scheduled polling reconciliation (polling authoritative).
- WhatsApp-style web chat customer channel (and exact evaluation REST endpoints `/api/eval/conversations` and `/api/eval/conversations/{id}/messages` wired to the real TMS sandbox).
- Multilingual agent (English, Hinglish, Hindi Devanagari, Tamil script) covering all 5 reason codes, confirmation step, 1-reminder cap, polite abuse closure, redirect, no-promise guardrails, and permanent `STOP` opt-out.
- Pincode format + TMS serviceability check (`GET /v1/pincodes/{pincode}`) before address write-backs.
- Operations console (Jinja2 + HTMX): live NDR queue, filters, conversation view, shipment timeline, human takeover, metrics & cost tracker.
- PII masking before external LLM calls and logs.

**Non-Scope (Pilot):**
- Live Meta WhatsApp Business API / BSP onboarding, template approvals, or phone-number verification.
- Payment gateway checkout hosting (TMS sends the prepaid payment link after `/payment-mode` write-back).
- Issuing actual refunds, discounts, credits, or free-delivery overrides.
- Courier mobile app modifications or route-optimization engine changes.
- Automated outbound voice calls (listed as optional **Bonus** only; not required for pilot acceptance).

---

## 6. Key Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| **Double-booked re-attempts** (past vendor incident caused courier penalties) | High | Deterministic `Idempotency-Key` per logical action + read-back verification before retry on lost response/timeout. |
| **TMS flakiness** (30 req/min, 429s, 500s, dropped webhooks) | High | Per-key token-bucket limiter, `Retry-After` honoring, bounded exponential backoff + jitter, polling backup. |
| **PII leakage to external LLM / logs** | Legal/High | Pre-LLM regex/field redaction tokens + structured log sanitizer; deterministic parser handles common intents with zero LLM call. |
| **Unauthorized promises** (discounts/refunds billed back to Dellivery) | Brand/Financial | Deterministic policy output filter + strict prompt rules forbidding refund/discount/free-delivery commitments. |
| **Non-compliance with `STOP` / spam rules** | Legal/High | Global & per-AWB opt-out check before every outbound send; `POST /v1/shipments/{awb}/opt-out` called immediately; max 1 reminder. |
| **Sunday / UTC-vs-IST date bugs** | Functional | All date logic uses `Asia/Kolkata` (`IST`). Reject Sundays and dates outside `[today, today+3]`. |
| **LLM cost exceeding ₹10 / rescued shipment** | Financial | Rules-first hybrid NLU (zero-cost deterministic path for clear intents/confirmations/STOP/dates/pincodes); LLM only on ambiguous turns; per-shipment cost ledger. |

---

## 7. Key Open Questions

1. Exact TMS sandbox response envelopes (pagination fields, error body shapes, `GET /v1/ndr?awb=...` vs `GET /v1/shipments/{awb}` write-back status fields, and webhook signature header, if any).
2. Eval behavior when `today + day_offset` (e.g., "tomorrow" / "day after tomorrow" in IST) falls on a **Sunday**—does the evaluator avoid Sundays or expect a next-day counter-proposal?
3. Whether `STOP` opt-out applies only per-shipment (`/v1/shipments/{awb}/opt-out`) or also across future shipments for the same customer phone (we will support both locally while calling the per-AWB TMS endpoint).
