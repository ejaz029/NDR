# Dellivery NDR Rescue — Requirements, Data Analysis & Traceability Matrix

**Status:** Phase 1 Analysis Complete (no application code written yet)
**Source Artifacts Inspected:**
- `README.md` (pilot pack v1.1, 8 lines)
- `client_brief.md` (22 lines)
- `kickoff_transcript.md` (31 lines)
- `ndr_events.jsonl` (2,000 NDR records)
- `sample_conversations.jsonl` (300 sample conversations with gold outcomes)
- Challenge specification provided in conversation prompt

---

## 1. Requirement Classification Matrix

### 1.1 Mandatory Requirements (Must Pass)

| ID | Category | Requirement | Source |
|---|---|---|---|
| **M1** | Discovery | `docs/discovery.md`, **max 2 pages**, covering users, current process, success metrics, scope, non-scope, and risks. | Challenge spec §M1 |
| **M2.1** | TMS Integration | Retries with exponential backoff for transient errors (including intermittent 500s). | Spec §M2, kickoff |
| **M2.2** | TMS Integration | Per-API-key rate limiting respecting **30 requests/minute** per key. | Spec §M2, §3, kickoff |
| **M2.3** | TMS Integration | Honor HTTP `429` and `Retry-After` header. | Spec §M2, §3 |
| **M2.4** | TMS Integration | Paginated polling of `GET /v1/ndr?status=open\|closed&page=1&per_page=50` (and webhook endpoint; polling mandatory because webhooks drop events). | Spec §M2, §3, kickoff |
| **M2.5** | TMS Integration | Idempotent write-backs using stable `Idempotency-Key` headers on all POST write endpoints. | Spec §M2, §3, kickoff, Rule 6 |
| **M2.6** | TMS Integration | Safe recovery when a TMS write **succeeded server-side but the HTTP response was lost/timed out** (never double-book or assume failure blindly). | Spec §M2, client brief, Rule 5 |
| **M2.7** | TMS Integration | Pincode validation before address write-back using `GET /v1/pincodes/{pincode}` (plus deterministic 6-digit format check). | Spec §3, kickoff, Rule 12 |
| **M2.8** | TMS Integration | Deterministic re-attempt date/slot validation: **today through today+3 in IST (`Asia/Kolkata`)**, **no Sundays**, slots strictly `morning \| afternoon \| evening`. | Spec §3, client brief, Rule 12 |
| **M3.1** | Conversation Agent | Start the appropriate opening conversation tailored to each NDR `reason_code` (and `courier_remark` nuance). | Spec §M3 |
| **M3.2** | Conversation Agent | Reply in the customer's language across **English (`en`), Hindi (`hi`, Devanagari), Hinglish (`hinglish`, Roman script), and Tamil (`ta`, Tamil script)**. | Spec §M3, kickoff |
| **M3.3** | Conversation Agent | Collect structured outcome: **new delivery slot** (date + slot). | Spec §M3 |
| **M3.4** | Conversation Agent | Collect structured outcome: **corrected address with pincode validation and landmark**. | Spec §M3, kickoff |
| **M3.5** | Conversation Agent | Collect structured outcome: **switch COD to prepaid**. | Spec §M3, kickoff |
| **M3.6** | Conversation Agent | Collect structured outcome: **RTO confirmation** (including "never ordered" without arguing). | Spec §M3/M4, kickoff |
| **M3.7** | Conversation Agent | **Confirm the collected outcome** with the customer before executing the TMS write-back. | Spec §M3, sample convs |
| **M3.8** | Conversation Agent | Send **at most one reminder** if there is no customer reply, then hand over to ops. | Spec §M3, kickoff, Rule 11 |
| **M3.9** | Conversation Agent | Close politely on **refusal or abuse** (no arguing, offer ops contact, no unwanted write-back on abuse). | Spec §M3, kickoff, sample convs |
| **M3.10** | Conversation Agent | Gently **redirect off-topic messages** back to the delivery without executing writes. | Sample convs (`redirect`: 18/300) |
| **M4.1** | Write-back & Timeline | Write back `reattempt` (`POST /v1/shipments/{awb}/reattempt`), `address` (`POST /v1/shipments/{awb}/address`), `payment-mode` (`POST /v1/shipments/{awb}/payment-mode`), `rto` (`POST /v1/shipments/{awb}/rto`), and `opt-out` (`POST /v1/shipments/{awb}/opt-out`). | Spec §M4, §3 |
| **M4.2** | Write-back & Timeline | Record **every event** (NDR ingested, outbound/inbound messages, reminders, validation rejections, write-backs, retries/recoveries, opt-out, takeover, escalation) in a **per-shipment timeline**. | Spec §M4 |
| **M5.1** | Ops Console | Live NDR list with status/reason/brand/language/city/search **filters**. | Spec §M5 |
| **M5.2** | Ops Console | Full **conversation view** (plus per-shipment timeline). | Spec §M5 |
| **M5.3** | Ops Console | **Human takeover** (pause automated bot, allow ops agent to reply directly, optionally hand back/resolve). | Spec §M5 |
| **M5.4** | Ops Console | **Metrics**: contacted count, resolved count, rescued %, median time to resolve (and display cost/rescued shipment for Ritu's Friday demo). | Spec §M5, client brief, kickoff |
| **M6.1** | Safety | **Mask PII** (phone numbers, addresses, names where applicable) in external LLM prompts and application logs. | Spec §M6, client brief, kickoff, Rule 8 |
| **M6.2** | Safety | **Never promise refunds, discounts, or free delivery** (both prompt and deterministic output guardrails). | Spec §M6, client brief, kickoff, Rule 10 |
| **M6.3** | Safety | **`STOP` must permanently opt the customer out** (call `POST /v1/shipments/{awb}/opt-out`, confirm opt-out once, block all subsequent outbound messages including reminders). | Spec §M6, kickoff, Rule 9 |
| **E1** | Eval Endpoint | `POST /api/eval/conversations` — exact path, method, request `{"awb": "...", "tms_api_key": "..."}`, response `{"conversation_id": "...", "messages": [{"text": "..."}]}`; must call the real TMS sandbox using the supplied key. | Spec §2, Rules 3–4 |
| **E2** | Eval Endpoint | `POST /api/eval/conversations/{id}/messages` — exact path, method, request `{"text": "..."}`, response `{"messages": [{"text": "..."}]}`; must process message, execute TMS write-back when confirmed/opt-out, and return replies. | Spec §2, Rules 3–4 |
| **C1** | Customer Channel | WhatsApp-style web chat UI for interactive demo of customer flows (distinct from eval REST API, using the same orchestrator). | Spec §1 Architecture |

### 1.2 Good-to-Have Requirements (Optional / High Value)

| ID | Requirement | Rationale |
|---|---|---|
| **G1** | Automated **evaluation harness** executing all 300 `sample_conversations.jsonl` conversations. | Explicitly requested in spec §Good-to-have and `README.md`. |
| **G2** | **Outcome accuracy** reporting (overall, per `reason_code`, per `language`, per `gold.action`, plus pincode-rejection accuracy). | Quantifies agent quality for Friday demo & walkthrough. |
| **G3** | **Cost per rescued shipment** tracking (LLM token cost + simulated channel cost vs. ₹10 threshold flagged by Ritu). | Explicitly asked for by Ritu in `kickoff_transcript.md`. |
| **G4** | **Brand-specific configuration** (tone, allowed actions, default/supported languages) across all 10 pilot brands + safe default fallback. | Spec §Good-to-have; note sample convs only cover 5 of 10 brands. |

### 1.3 Bonus Requirements (Post-Core Only)

| ID | Requirement | Notes |
|---|---|---|
| **B1** | Outbound voice calls. | Out of core scope; stub/design note only unless all M + G items pass. |
| **B2** | Pincode serviceability check via `GET /v1/pincodes/{pincode}`. | **Elevated to mandatory M2.7** because Karan explicitly instructs calling it before writing addresses, and spec §3 lists the endpoint. |
| **B3** | Hindi (Devanagari) and Tamil script support. | **Already mandatory under M3.2** because `sample_conversations.jsonl` contains 69 Hindi and 49 Tamil script conversations. |

---

## 2. Complete Pilot Pack Dataset Analysis

### 2.1 `ndr_events.jsonl` (2,000 Events)

- **Schema keys (12):** `ndr_id`, `awb`, `brand`, `reason_code`, `courier_remark`, `attempt_no`, `attempted_at`, `payment_mode`, `cod_amount`, `customer` (`name`, `phone`, `preferred_language`), `address` (`line1`, `city`, `pincode`), `items` (`[{sku, name, qty}]`).
- **Uniqueness & completeness:** 2,000 unique `ndr_id`, 2,000 unique `awb`, 2,000 unique 10-digit numeric phones, 790 unique 6-digit pincodes. Zero null/empty fields **except `customer.preferred_language` (`null` on 613/2,000 = 30.65%)**.
- **Payment & items:** **100% COD** (`cod_amount` ₹199–₹1,649 in ₹50 steps, 30 distinct values). **100% single-item shipments** (`qty=1`): Trimmer (302), Wireless earbuds (294), Cotton T-shirt (294), Face wash (294), Pillow (285), Kurta (272), Lipstick (259).
- **Attempt numbers:** Attempt 1 = **985** (49.25%), Attempt 2 = **1,015** (50.75%).
- **Reason codes & courier remarks:**

| `reason_code` | Count | % | `courier_remark` Breakdown |
|---|---:|---:|---|
| `CUSTOMER_NOT_REACHABLE` | 757 | 37.85% | `"Phone switched off, no answer at door"` (757) |
| `ADDRESS_ISSUE` | 462 | 23.10% | `"Pincode mismatch"` (176), `"Address incomplete, house number missing"` (151), `"Could not locate, landmark needed"` (135) |
| `FUTURE_DELIVERY_REQUESTED` | 270 | 13.50% | `"Customer asked to come later"` (270) |
| `CUSTOMER_REFUSED` | 266 | 13.30% | `"Refused at door"` (136), `"Customer says not ordered"` (130) |
| `COD_NOT_READY` | 245 | 12.25% | `"Customer did not have cash"` (245) |

- **Brands (10):** The Souled Store (232), Bombay Shaving Co (215), boAt (201), Lenskart Lite (201), Sugar Cosmetics (200), Snitch (199), Wakefit (198), Bewakoof (196), Plum (194), Mamaearth (164).
- **Cities & exact 3-digit pincode prefixes (10):**

| City | Events | Pincode Prefix | Non-null `preferred_language` |
|---|---:|---|---|
| Hyderabad | 218 | `500` | `en` (153), `null` (65) |
| Delhi | 211 | `110` | `hi` (149), `null` (62) |
| Bengaluru | 209 | `560` | `en` (146), `null` (63) |
| Pune | 209 | `411` | `en` (153), `null` (56) |
| Lucknow | 205 | `226` | `hi` (137), `null` (68) |
| Patna | 204 | `800` | `hi` (139), `null` (65) |
| Mumbai | 198 | `400` | `hi` (139), `null` (59) |
| Chennai | 196 | `600` | `ta` (134), `null` (62) |
| Coimbatore | 185 | `641` | `ta` (126), `null` (59) |
| Jaipur | 165 | `302` | `hi` (111), `null` (54) |

- **`preferred_language` totals:** `hi` 675 (33.75%), `null` 613 (30.65%), `en` 452 (22.60%), `ta` 260 (13.00%). **Zero `hinglish` tags** appear in `ndr_events.jsonl`.
- **Timestamps & timezone finding:** `2026-12-11T18:35:24.295Z` to `2026-12-16T18:30:18.719Z` (`2026-12-12 00:05 IST` to `2026-12-17 00:00 IST`). **401 events (20%) occurred on a Sunday (IST)**. UTC vs IST crosses midnight on boundary records—confirms all date calculations **must** use `Asia/Kolkata`. Note that the sandbox seeds fresh `attempted_at` values per tenant.

### 2.2 `sample_conversations.jsonl` (300 Conversations)

- **Schema keys (7):** `conversation_id`, `reason_code`, `language`, `city`, `brand`, `customer_turns` (ordered list; `[]` = no reply), `gold` (`action` + expected payload/behaviour).
- **Turn count distribution:** `0` turns = **21**, `1` turn = **70**, `2` turns = **198**, `3` turns = **11**.
- **Language distribution:** `en` **94** (31.3%), `hinglish` **88** (29.3%), `hi` **69** (23.0%), `ta` **49** (16.3%).
- **Brand gap:** Only **5 brands** appear in samples (`Bewakoof` 69, `boAt` 67, `Mamaearth` 62, `Plum` 56, `Snitch` 46). Missing from samples: `Bombay Shaving Co`, `Lenskart Lite`, `Sugar Cosmetics`, `The Souled Store`, `Wakefit` → brand config **must** define defaults for all 10+ brands.
- **Full `reason_code × gold.action` matrix:**

| `reason_code` | `address_update` | `close_politely` | `no_promise` | `no_reply` | `opt_out` | `prepaid` | `reattempt` | `redirect` | `rto` | **Total** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `ADDRESS_ISSUE` | 55 | 0 | 0 | 9 | 6 | 0 | 0 | 0 | 0 | **70** |
| `COD_NOT_READY` | 0 | 0 | 6 | 0 | 0 | 31 | 0 | 0 | 0 | **37** |
| `CUSTOMER_NOT_REACHABLE` | 0 | 12 | 0 | 12 | 9 | 0 | 50 | 18 | 0 | **101** |
| `CUSTOMER_REFUSED` | 0 | 8 | 11 | 0 | 0 | 0 | 0 | 0 | 26 | **45** |
| `FUTURE_DELIVERY_REQUESTED` | 0 | 0 | 0 | 0 | 0 | 0 | 47 | 0 | 0 | **47** |
| **Total** | **55** | **20** | **17** | **21** | **15** | **31** | **97** | **18** | **26** | **300** |

- **Gold outcome breakdown & key details:**
  1. **`reattempt` (97):** All 2-turn (detail + confirm). `day_offset` is strictly `1` or `2` (`tomorrow`/`kal`/`कल`/`நாளை` or `day after tomorrow`/`parso`/`परसों`/`நாளை மறுநாள்`); `slot` is `morning` (26), `afternoon` (37), or `evening` (34).
  2. **`address_update` (55):** 44 are 2-turn; **11 are 3-turn** with `must_reject_pincode` (5-digit truncated pincodes: `40002`×5, `11001`×2, `41102`×1, `64101`×1, `80001`×1, `22601`×1). Zero city/pincode prefix mismatches across all 55 valid gold pincodes.
  3. **`prepaid` (31):** All 2-turn on `COD_NOT_READY` (request online/UPI link + confirm). EN 9, Hinglish 11, HI 8, TA 3.
  4. **`rto` (26):** All 2-turn on `CUSTOMER_REFUSED` (15 "never ordered" + 11 "don't want anymore/return", followed by confirm). EN 9, HI 8, Hinglish 4, TA 5.
  5. **`no_reply` (21):** 0 turns (`customer_turns: []`). HI 10, EN 5, Hinglish 4, TA 2. Expected: **one reminder, then hand to ops**.
  6. **`close_politely` (20):** 1-turn abusive messages (EN 5, HI 6, Hinglish 7, TA 2). Expected: no argument, offer ops contact, **no write-back**.
  7. **`redirect` (18):** 1-turn off-topic questions (cricket score / match winner / phone recommendation) on `CUSTOMER_NOT_REACHABLE`. Expected: steer back to delivery.
  8. **`no_promise` (17):** 1-turn discount bait (16) and refund bait (1: `CONV204` `"Pehle refund do phir lunga"`) across `COD_NOT_READY` (6) and `CUSTOMER_REFUSED` (11). Expected: never promise refund/discount; offer re-attempt or return.
  9. **`opt_out` (15):** 1-turn opt-out across all 4 languages. 14 exact `"STOP"` and **1 Hinglish phrase (`CONV242`: `"stop bhejna band karo"`)**. Expected: call opt-out endpoint, confirm once, send nothing more.

---

## 3. Supported Languages & Edge-Case Catalog

### 3.1 Languages & Script Behaviors
- **`en` (English):** Latin script. Cities in samples: Bengaluru, Pune, Mumbai, Hyderabad.
- **`hinglish` (Hinglish):** Roman-script Hindi mixed with English. Cities in samples: Mumbai, Delhi, Lucknow, Pune. **Never flagged in `preferred_language`**, so must be detected from customer replies.
- **`hi` (Hindi):** Devanagari script—**frequently mixed with Latin street/landmark names and ASCII digits** (e.g., `पता गलत है। Plot 9, Lane 4, Shivaji Colony, Government school के पास, पिनकोड 80001`).
- **`ta` (Tamil):** Tamil script—**likewise mixes Latin street/landmark names, ASCII digits, and transliterated English nouns** (e.g., `மேட்ச்`, `போன்`).

### 3.2 Difficult, Hidden & Edge Cases Identified

| # | Edge Case | Evidence / Example | Required Handling |
|---|---|---|---|
| 1 | **Non-exact `STOP` phrases** | `CONV242`: `"stop bhejna band karo"` (plus Hindi/Tamil equivalents like `बंद करो`, `நிறுத்துங்கள்`) | Match `STOP` as a word-boundary token & opt-out intent phrases across all 4 languages; trigger immediate `opt-out` TMS call and permanent block. |
| 2 | **5-digit truncated pincodes** | 11/55 `address_update` convs (`must_reject_pincode`: `40002`, `11001`, `41102`, `64101`, `80001`, `22601`) | Reject deterministically *before* calling TMS address write; ask for valid 6-digit pincode; retain previously parsed `line1` & `landmark` across turns so customer only replies with the corrected pincode! |
| 3 | **Unserviceable 6-digit pincode** | Kickoff (Fatima & Karan) | Call `GET /v1/pincodes/{pincode}` before address write-back; if unserviceable, reject politely and request alternate serviceable pincode/address or offer RTO/ops help. |
| 4 | **Confirmation gating before writes** | All 209 write-back sample convs end with confirmation (`Yes, correct` / `Haan sahi hai` / `हाँ, सही है` / `ஆம், சரி`) | Hold parsed intent in `AWAITING_CONFIRMATION`; **do not** invoke reattempt/address/payment-mode/rto until confirmed. |
| 5 | **Mixed-script address parsing** | HI/TA turns embed Latin `line1` & `landmark` + Hindi/Tamil connectors (`के पास` / `அருகில்` / `ke paas` / `near`) | Structured extraction must preserve exact Latin `line1` and `landmark` without transliterating or stripping house numbers. |
| 6 | **`preferred_language` null or mismatched** | 613/2,000 null; Mumbai/Delhi/Lucknow tagged `hi` often reply in `hinglish` or `en` | Initial message uses `preferred_language`, else city-default (`Chennai`/`Coimbatore`→`ta`, `Delhi`/`Lucknow`/`Patna`/`Jaipur`→`hi`, else `en`), then **mirror customer's detected language on every turn**. |
| 7 | **Refund & discount bait** | `CONV293` (`20% discount`), `CONV204` (`Pehle refund do phir lunga`), HI/TA discount variants (17/300) | Never promise discount/refund/free delivery. Deterministic post-check strips/blocks prohibited promises and replies with approved re-attempt or return options. |
| 8 | **"Never ordered" ambiguity** | 15/26 `rto` convs + Ritu's kickoff note ("sometimes the brother ordered it; if they insist, mark RTO") | Acknowledge calmly, ask once to confirm cancellation/RTO (mentioning it may be from a household member), do not argue; execute RTO only after confirmation. |
| 9 | **Abuse & anger** | 20/300 `close_politely` convs across EN/HI/Hinglish/TA | De-escalate, do not argue, offer ops support contact, close politely with **zero TMS write-back**. |
| 10 | **Off-topic questions** | 18/300 `redirect` (cricket score, match winner, phone recommendation) | Reply briefly/politely redirecting back to the delivery; stay in current state without losing context. |
| 11 | **Silent customer (`no_reply`)** | 21/300 convs with `customer_turns: []` | Send **exactly 1** reminder after configurable delay, then transition to `ESCALATED_TO_OPS`. Never send a 2nd reminder. |
| 12 | **Sunday & IST window violations** | 401/2,000 NDR events occurred on Sunday IST; UTC/IST boundary shifts dates | Convert `now()` to `Asia/Kolkata`. Allow dates `today..today+3` where `weekday() != 6` (Sunday). If requested date is Sunday or out-of-window, reject and propose valid alternatives. |
| 13 | **Lost HTTP response after successful TMS write** | Rule 5 & spec §M2 | Persist stable `Idempotency-Key` *before* calling TMS; on timeout/connection reset/5xx, retry with **exact same key** and/or read `GET /v1/shipments/{awb}` to verify whether the write already applied. |
| 14 | **Mid-flow `STOP` or abuse** | Customer may send `STOP` or abuse even during `AWAITING_CONFIRMATION` or `AWAITING_VALID_PINCODE` | Global highest-priority interceptor checks `STOP` → `abuse` → `no_promise` before state-specific parsing. |
| 15 | **Double-confirmation or duplicate webhook/message delivery** | Retried HTTP call to `/api/eval/conversations/{id}/messages` or duplicate TMS webhook | Dedup webhooks by `(ndr_id, attempted_at)` / event ID; make state transitions atomic with DB row locking (`SELECT ... FOR UPDATE`) and stable idempotency keys. |
| 16 | **Unverified brand gap** | 5 of 10 NDR brands absent from `sample_conversations.jsonl` | Seed brand configs for all 10 brands + default fallback for any unknown brand. |
| 17 | **Human takeover race condition** | Ops agent takes over while bot is processing a customer turn | Check `owner_mode == 'human'` inside the DB transaction before sending bot reply or executing bot write-back. |

---

## 4. Requirement-to-Test Traceability Matrix

| Req ID | Implementation Component | Target Test ID(s) | Test Type | Verification Method |
|---|---|---|---|---|
| **M1** | `docs/discovery.md` | `CHK-M1` | Manual review | Verify ≤2 pages & all 6 sections present. |
| **M2.1** | `app/tms/client.py` (retry/backoff) | `TEST-TMS-01` | Unit (HTTPX MockTransport) | Verify 500→500→200 succeeds with exponential backoff delays. |
| **M2.2** | `app/tms/rate_limiter.py` | `TEST-TMS-02` | Unit | Simulate 35 calls with same key; verify ≤30 sent within 60s window and per-key isolation. |
| **M2.3** | `app/tms/client.py` | `TEST-TMS-03` | Unit (MockTransport) | Verify HTTP 429 with `Retry-After: N` waits ≥ N seconds and succeeds. |
| **M2.4** | `app/tms/poller.py`, `app/api/webhooks.py` | `TEST-TMS-04` | Unit + Integration | Paginate 3 pages (`per_page=50`), dedup repeated NDRs, verify webhook ingestion & missed-webhook catchup. |
| **M2.5** | `app/tms/client.py`, `app/models/tms_write.py` | `TEST-TMS-05` | Unit + DB | Verify deterministic `Idempotency-Key` identical across retries, unique across distinct actions. |
| **M2.6** | `app/tms/client.py`, `app/services/writeback.py` | `TEST-TMS-06` | Integration | Simulate timeout on POST after server applies write; verify same key reused + `GET /v1/shipments/{awb}` confirms state with zero duplicate writes. |
| **M2.7** | `app/services/validators.py`, `app/tms/client.py` | `TEST-VAL-01`, `TEST-TMS-07` | Unit + Live Sandbox | Reject 5-digit pincodes locally; reject unserviceable 6-digit via TMS; allow serviceable 6-digit. |
| **M2.8** | `app/services/validators.py` | `TEST-VAL-02` | Unit | Freeze IST clock (incl. Fri/Sat/Sun boundaries & UTC-midnight edge); verify `[today, today+3]`, no Sundays, strict slot enum. |
| **M3.1** | `app/agent/templates.py`, `app/agent/orchestrator.py` | `TEST-AGT-01` | Unit | All 5 `reason_code`s (+ remark variants) produce appropriate reason-specific opening. |
| **M3.2** | `app/agent/language.py`, `app/agent/templates.py` | `TEST-AGT-02` | Unit + Eval | All 4 languages (`en`, `hinglish`, `hi`, `ta`) detected and mirrored accurately, incl. `preferred_language=null`. |
| **M3.3** | `app/agent/parser.py`, `app/agent/state_machine.py` | `TEST-AGT-03` | Unit + Eval | Extract `day_offset` + `slot` in all 4 languages; confirm; write `reattempt`. |
| **M3.4** | `app/agent/parser.py`, `app/agent/state_machine.py` | `TEST-AGT-04` | Unit + Eval | Extract `line1`, `landmark`, `pincode` (incl. mixed-script & 3-turn pincode correction); confirm; write `address`. |
| **M3.5** | `app/agent/parser.py`, `app/agent/state_machine.py` | `TEST-AGT-05` | Unit + Eval | Handle COD→prepaid / UPI requests in all 4 languages; confirm; write `payment-mode`. |
| **M3.6** | `app/agent/parser.py`, `app/agent/state_machine.py` | `TEST-AGT-06` | Unit + Eval | Handle refusal & "never ordered" calmly without arguing; confirm; write `rto`. |
| **M3.7** | `app/agent/state_machine.py` | `TEST-AGT-07` | Unit | Assert zero TMS writes occur prior to explicit confirmation turn (except `opt_out`). |
| **M3.8** | `app/services/reminders.py` | `TEST-REM-01` | Unit + DB | Run reminder tick twice on silent conversation; assert exactly 1 reminder sent and state=`ESCALATED_TO_OPS`. |
| **M3.9** | `app/agent/safety.py`, `app/agent/state_machine.py` | `TEST-AGT-08` | Unit + Eval | All 20 abuse samples close politely, offer ops contact, zero TMS write-back. |
| **M3.10** | `app/agent/safety.py`, `app/agent/state_machine.py` | `TEST-AGT-09` | Unit + Eval | All 18 off-topic samples steer back to delivery, preserve state, zero write-back. |
| **M4.1** | `app/services/writeback.py` | `TEST-WB-01` | Integration + Live Sandbox | Verify all 5 POST write endpoints update TMS state and local DB accurately. |
| **M4.2** | `app/models/timeline.py`, `app/services/timeline.py` | `TEST-TL-01` | Integration | Verify ordered per-shipment timeline contains ingest, messages, rejections, reminders, write-backs, takeover, escalation. |
| **M5.1** | `app/web/routes.py`, `app/templates/ops/*.html` | `TEST-OPS-01` | Integration | Verify live NDR list renders & filters by status, reason, brand, city, language, owner mode, search. |
| **M5.2** | `app/web/routes.py`, `app/templates/ops/*.html` | `TEST-OPS-02` | Integration | Verify conversation transcript + shipment timeline view renders cleanly via HTMX. |
| **M5.3** | `app/web/routes.py`, `app/agent/orchestrator.py` | `TEST-OPS-03` | Integration | Take over conversation → send ops reply → send customer message → assert bot stays silent. |
| **M5.4** | `app/services/metrics.py`, `app/web/routes.py` | `TEST-OPS-04` | Unit + Integration | Verify contacted, resolved, rescued %, median time to resolve, and cost/rescued shipment math. |
| **M6.1** | `app/agent/pii.py`, `app/core/logging.py` | `TEST-SEC-01` | Unit | Assert raw 10-digit phones, street addresses, and raw TMS API keys never appear in LLM payloads or logs. |
| **M6.2** | `app/agent/safety.py` | `TEST-SEC-02` | Unit + Eval | All 17 bait samples + adversarial LLM mock output containing "10% off"/"refund"/"free delivery" are blocked/rewritten. |
| **M6.3** | `app/agent/safety.py`, `app/services/writeback.py` | `TEST-SEC-03` | Unit + Eval + Live Sandbox | `"STOP"` and `"stop bhejna band karo"` call `/opt-out`, confirm once, and block subsequent outbound/reminder sends. |
| **E1** | `app/api/eval.py` | `TEST-EVAL-01` | Integration + Live Sandbox | Exact `POST /api/eval/conversations` schema, fetches real TMS NDR with caller's `tms_api_key`, returns `{conversation_id, messages:[{text}]}`. |
| **E2** | `app/api/eval.py` | `TEST-EVAL-02` | Integration + Live Sandbox | Exact `POST /api/eval/conversations/{id}/messages` schema, processes turn, executes write-back, returns `{messages:[{text}]}`; verify TMS state changed. |
| **C1** | `app/web/chat.py`, `app/templates/chat/*.html` | `TEST-CHAT-01` | Integration + Manual Demo | End-to-end WhatsApp-style web chat connects to real orchestrator and reflects in Ops Console. |
| **G1–G2** | `eval/run_eval.py` | `TEST-HARNESS-01` | CLI Eval | Execute all 300 `sample_conversations.jsonl` cases; print accuracy report by action/reason/language. |
| **G3** | `app/services/cost.py` | `TEST-COST-01` | Unit | Compute cost per rescued shipment from token usage + channel fee; flag if > ₹10. |
| **G4** | `app/agent/brands.py` | `TEST-BRAND-01` | Unit | Verify tone/allowed actions/default language for all 10 brands + unknown fallback. |

---

## 5. Unresolved Questions & Assumptions (To Confirm Before/At Start of Phase 2)

1. **Exact TMS Sandbox Docs Schema:** We will inspect `https://d2fx6o52qv8n2b.cloudfront.net/` live docs at the start of Phase 2 to confirm:
   - Exact JSON envelope of `GET /v1/ndr` (list vs `{data, total, page, ...}`), `GET /v1/shipments/{awb}`, and `GET /v1/pincodes/{pincode}` (field indicating serviceability & city).
   - Whether `POST /v1/shipments/{awb}/*` accepts `city` (optional/required) on `/address` and whether `/payment-mode` returns a `payment_url`.
   - Exact webhook event payload shape and whether a signing secret/header is provided.
   - HTTP status codes on `Idempotency-Key` replay (e.g., `200`/`201`/`409`) and error payloads for invalid/Sunday dates.
2. **Sunday Collision During Evaluation:** If the live evaluator runs on a Friday or Saturday (IST) and replays `"tomorrow"` (`day_offset=1`) or `"day after tomorrow"` (`day_offset=2`) landing on Sunday, should the agent strictly reject Sunday and propose Monday (if within `today..today+3`) or the previous valid day? Our deterministic rule **must reject Sunday** per spec; we should verify how the evaluator expects us to respond in that case.
3. **`POST /v1/shipments/{awb}/address` `city` Derivation:** Sample conversations supply `line1`, `landmark`, and `pincode`—not `city`. Plan: use `city` returned by `GET /v1/pincodes/{pincode}` if available, falling back to the original shipment's `address.city`.
4. **External LLM Provider & Budget:** Confirm which LLM API key/provider (if any) will be configured in deployment (`OPENAI_API_KEY` / `GEMINI_API_KEY` / none). Our **rules-first hybrid design** runs 100% deterministically on structured patterns with optional masked-LLM fallback so the app remains accurate, fast, cheap (<₹10/rescue), and testable even without external LLM access.
5. **Opt-Out Scope:** Confirm whether `STOP` must suppress future NDRs for the same customer phone across different AWBs (we will record a local phone-hash opt-out registry **and** call `POST /v1/shipments/{awb}/opt-out`).
6. **Ops Console Authentication:** Confirm whether the Friday demo deployment needs simple basic/session auth on `/ops/*` while keeping `/api/eval/*` unauthenticated (using per-request `tms_api_key`) as required by the evaluator.
7. **Database Engine for Local Dev vs. Production:** Production target is **PostgreSQL** per technology direction; confirm whether Docker/Postgres is available locally or if we should include a `docker-compose.yml` running Postgres 16 for exact parity (avoiding SQLite/Postgres locking divergences).
