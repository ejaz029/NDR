"""Conversation orchestrator coordinating state, safety, handlers, and TMS client."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.agent import handlers, language, parser, safety, templates
from app.agent.brands import (
    ALLOWED_TMS_ACTIONS,
    BrandRegistry,
    disallowed_action_message,
    get_default_brand_registry,
)
from app.core.logging import log_event
from app.models.conversation import Conversation
from app.services.shipment_tracker import ShipmentTracker
from app.services.state_manager import StateManager
from app.tms.client import TmsClient
from app.tms.exceptions import TmsError, TmsNotFoundError
from app.tms.idempotency import build_idempotency_key

logger = logging.getLogger(__name__)

TmsClientFactory = Callable[[str], TmsClient]

_TERMINAL_SILENT_STAGES = frozenset({"OPTED_OUT", "CLOSED_POLITELY"})
_ACTION_OUTCOME_MAP = {
    "reattempt": "REATTEMPT_SCHEDULED",
    "address": "ADDRESS_UPDATED",
    "payment_mode": "PREPAID_PENDING",
    "rto": "RTO_CONFIRMED",
    "opt_out": "OPTED_OUT",
}


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ConversationOrchestrator:
    """Rules-first, DB-backed NDR rescue orchestrator.

    Reuses the M2 ``TmsClient`` for all reads, pincode serviceability checks,
    and confirmed idempotent write-backs. Never executes a write before explicit
    customer confirmation (except immediate ``OPTED_OUT``).
    """

    def __init__(
        self,
        state: StateManager,
        *,
        tms_client_factory: TmsClientFactory | None = None,
        now_fn: Callable[[], datetime] | None = None,
        brand_registry: BrandRegistry | None = None,
    ) -> None:
        self.state = state
        self.tracker = ShipmentTracker(state.session)
        self._tms_client_factory = tms_client_factory or (lambda key: TmsClient(key))
        self._now_fn = now_fn
        self._brands = brand_registry or get_default_brand_registry()

    # ------------------------------------------------------------------
    # Public entry points
    # ------------------------------------------------------------------

    def start_conversation(self, *, awb: str, tms_api_key: str) -> tuple[str, list[str]]:
        """Fetch NDR from TMS, create persistent conversation, and return opening reply."""
        cleaned_awb = awb.strip()
        cleaned_key = tms_api_key.strip()
        tenant = self.state.upsert_tenant(cleaned_key)

        with self._tms_client_factory(cleaned_key) as client:
            page = client.list_ndrs(awb=cleaned_awb)

        matching = [item for item in page.data if item.awb == cleaned_awb]
        if not matching:
            raise TmsNotFoundError(
                f"No NDR found for AWB '{cleaned_awb}'.",
                status_code=404,
                error_code="NDR_NOT_FOUND",
            )
        ndr = matching[0]
        brand_cfg = self._brands.get(ndr.brand)
        detected_lang = language.detect_initial_language(
            ndr.customer.preferred_language,
            ndr.address.city,
        )
        initial_lang = brand_cfg.resolve_language(detected_lang)
        conv = self.state.create_conversation(
            tenant_id=tenant.id,
            ndr=ndr,
            initial_language=initial_lang,
        )
        shipment = self.tracker.upsert_from_ndr(
            tenant_id=tenant.id,
            ndr=ndr,
            conversation_id=conv.id,
        )
        self.state.add_event(
            conversation_id=conv.id,
            awb=conv.awb,
            event_type="ndr_ingested",
            summary=f"Ingested {ndr.reason_code} ({ndr.courier_remark})",
            metadata={"ndr_id": ndr.ndr_id, "attempt_no": ndr.attempt_no},
        )

        # Never message an already opted-out customer.
        if self.state.is_opted_out(tenant.id, conv.awb):
            conv.stage = "OPTED_OUT"
            conv.final_outcome = "OPTED_OUT"
            conv.closed_at = _utcnow()
            self.tracker.mark_conversation_started(
                shipment=shipment,
                conversation_id=conv.id,
                language=initial_lang,
                contacted=False,
            )
            self.tracker.mark_local_opt_out(
                shipment=shipment,
                conversation_id=conv.id,
                tms_synced=True,
            )
            self.state.add_event(
                conversation_id=conv.id,
                awb=conv.awb,
                event_type="opt_out_suppressed",
                summary="Skipped outbound opener because customer already opted out.",
            )
            self.state.commit()
            return conv.id, []

        opening = brand_cfg.style_prefix(initial_lang) + templates.opening_message(
            reason_code=conv.reason_code,
            courier_remark=conv.courier_remark,
            awb=conv.awb,
            brand=conv.brand,
            cod_amount=conv.cod_amount,
            language=initial_lang,
        )
        safe_opening = self._apply_output_policy(conv, opening)
        self.state.add_message(
            conversation_id=conv.id,
            direction="outbound",
            sender="bot",
            body=safe_opening,
            language=initial_lang,
            intent="opening",
        )
        self.tracker.mark_conversation_started(
            shipment=shipment,
            conversation_id=conv.id,
            language=initial_lang,
            contacted=True,
        )
        conv.last_outbound_json = [safe_opening]
        self.state.commit()
        return conv.id, [safe_opening]

    def handle_message(self, *, conversation_id: str, text: str) -> list[str]:
        """Process one inbound customer message and return outbound bot replies."""
        conv = self.state.get_conversation(conversation_id, lock=True)
        if conv is None:
            raise LookupError(f"Conversation '{conversation_id}' not found.")

        cleaned = text.strip()

        # Terminal guard: never send further messages after OPTED_OUT or CLOSED_POLITELY.
        if conv.stage in _TERMINAL_SILENT_STAGES:
            return []

        # Human takeover guard: suppress automatic replies while an operator owns the thread.
        if getattr(conv, "owner_mode", "bot") == "human":
            lang = language.detect_turn_language(cleaned, conv.language)
            conv.language = lang
            inbound_msg = self.state.add_message(
                conversation_id=conv.id,
                direction="inbound",
                sender="customer",
                body=cleaned,
                language=lang,
                intent="human_owned_inbound",
            )
            shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
            if shipment is not None:
                self.tracker.record_customer_response(
                    shipment=shipment,
                    conversation_id=conv.id,
                    message_id=inbound_msg.id,
                    language=lang,
                )
            self.state.add_event(
                conversation_id=conv.id,
                awb=conv.awb,
                event_type="bot_suppressed_human_takeover",
                summary="Suppressed automated reply because an operator owns this conversation.",
            )
            conv.last_inbound_text = cleaned
            self.state.commit()
            return []

        # Duplicate retry guard: return prior reply without re-executing any write.
        if (
            conv.last_inbound_text is not None
            and conv.last_inbound_text == cleaned
            and conv.stage == "RESOLVED"
            and conv.last_outbound_json
        ):
            self.state.add_event(
                conversation_id=conv.id,
                awb=conv.awb,
                event_type="duplicate_message_ignored",
                summary="Ignored retried inbound message on resolved conversation.",
            )
            self.state.commit()
            return list(conv.last_outbound_json)

        # Already resolved: avoid re-writing; gently acknowledge.
        if conv.stage == "RESOLVED":
            lang = language.detect_turn_language(cleaned, conv.language)
            conv.language = lang
            self.state.add_message(
                conversation_id=conv.id,
                direction="inbound",
                sender="customer",
                body=cleaned,
                language=lang,
                intent="post_resolution",
            )
            if safety.is_opt_out(cleaned):
                return self._handle_opt_out(conv, cleaned, lang)
            reply = self._apply_output_policy(
                conv,
                templates.redirect_to_delivery(lang, conv.awb)
                if safety.is_off_topic(cleaned)
                else (conv.last_outbound_json[-1] if conv.last_outbound_json else ""),
            )
            replies = [reply] if reply else []
            for r in replies:
                self.state.add_message(
                    conversation_id=conv.id,
                    direction="outbound",
                    sender="bot",
                    body=r,
                    language=lang,
                    intent="already_resolved",
                )
            conv.last_inbound_text = cleaned
            self.state.commit()
            return replies

        # Detect and update language dynamically on every turn (clamped to brand languages).
        brand_cfg = self._brands.get(conv.brand)
        detected_lang = language.detect_turn_language(cleaned, conv.language)
        lang = brand_cfg.resolve_language(detected_lang)
        conv.language = lang
        inbound_msg = self.state.add_message(
            conversation_id=conv.id,
            direction="inbound",
            sender="customer",
            body=cleaned,
            language=lang,
        )
        shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
        if shipment is not None:
            self.tracker.record_customer_response(
                shipment=shipment,
                conversation_id=conv.id,
                message_id=inbound_msg.id,
                language=lang,
            )

        # ------------------------------------------------------------------
        # Global Safety Interceptors (Priority Order)
        # ------------------------------------------------------------------
        # 1. Abuse -> polite close, NO argument, NO TMS write-back.
        # Checked before opt-out so insults like "stop wasting my time" close politely.
        if safety.is_abuse(cleaned):
            if shipment is not None:
                self.tracker.mark_human_review(
                    shipment=shipment,
                    conversation_id=conv.id,
                    reason="abusive_message_closed_politely",
                    outcome="CLOSED_POLITELY",
                )
            return self._finish_turn(
                conv,
                cleaned,
                templates.close_politely(lang),
                next_stage="CLOSED_POLITELY",
                final_outcome="CLOSED_POLITELY",
                intent="abuse_close",
                event_type="closed_politely",
                event_summary="Closed politely due to abusive message; no TMS write-back.",
            )

        # 2. Intent-aware STOP / opt-out -> immediate TMS opt-out + single confirmation.
        if safety.is_opt_out(cleaned):
            return self._handle_opt_out(conv, cleaned, lang)

        # 3. Discount / refund / free-delivery bait -> strict no-promise refusal.
        if safety.is_promise_bait(cleaned):
            return self._finish_turn(
                conv,
                cleaned,
                templates.no_promise(lang),
                next_stage=conv.stage,
                final_outcome=conv.final_outcome,
                intent="no_promise",
                event_type="safety_no_promise",
                event_summary="Refused discount/refund promise; offered approved options.",
            )

        # 4. Off-topic redirect -> preserve state and steer back to delivery.
        if safety.is_off_topic(cleaned):
            outcome = conv.final_outcome or "REDIRECTED"
            return self._finish_turn(
                conv,
                cleaned,
                templates.redirect_to_delivery(lang, conv.awb),
                next_stage=conv.stage,
                final_outcome=outcome,
                intent="redirect",
                event_type="off_topic_redirect",
                event_summary="Redirected off-topic message back to delivery.",
            )

        # ------------------------------------------------------------------
        # Confirmation Gate
        # ------------------------------------------------------------------
        if conv.stage == "AWAITING_CONFIRMATION" and conv.pending_action_json:
            return self._handle_confirmation_turn(conv, cleaned, lang)

        # ------------------------------------------------------------------
        # Reason-Specific Dialogue Handlers
        # ------------------------------------------------------------------
        return self._dispatch_reason_handler(conv, cleaned, lang)

    def send_reminder(self, *, conversation_id: str) -> list[str]:
        """Send at most ONE reminder for a silent conversation, then escalate to ops."""
        conv = self.state.get_conversation(conversation_id, lock=True)
        if conv is None:
            raise LookupError(f"Conversation '{conversation_id}' not found.")

        if conv.stage in _TERMINAL_SILENT_STAGES | {"RESOLVED", "NEEDS_HUMAN_REVIEW"}:
            return []

        if conv.reminder_count >= 1:
            conv.stage = "NEEDS_HUMAN_REVIEW"
            conv.final_outcome = "NO_REPLY"
            conv.closed_at = _utcnow()
            shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
            if shipment is not None:
                self.tracker.mark_human_review(
                    shipment=shipment,
                    conversation_id=conv.id,
                    reason="no_reply_after_one_reminder",
                    outcome="NO_REPLY",
                    contact_status="no_reply",
                )
            self.state.add_event(
                conversation_id=conv.id,
                awb=conv.awb,
                event_type="escalated_no_reply",
                summary="One reminder already sent with no reply; marked for ops follow-up.",
            )
            self.state.commit()
            return []

        conv.reminder_count = 1
        conv.stage = "REMINDER_SENT"
        reply = self._apply_output_policy(conv, templates.single_reminder(conv.language, conv.awb))
        self.state.add_message(
            conversation_id=conv.id,
            direction="outbound",
            sender="bot",
            body=reply,
            language=conv.language,
            intent="reminder",
        )
        self.state.add_event(
            conversation_id=conv.id,
            awb=conv.awb,
            event_type="reminder_sent",
            summary="Sent single allowed reminder to unresponsive customer.",
        )
        conv.last_outbound_json = [reply]
        self.state.commit()
        return [reply]

    # ------------------------------------------------------------------
    # Internal turn helpers
    # ------------------------------------------------------------------

    def _handle_confirmation_turn(
        self,
        conv: Conversation,
        text: str,
        lang: str,
    ) -> list[str]:
        verdict = parser.parse_confirmation(text)
        if verdict == "confirm":
            pending = conv.pending_action_json or {}
            return self._execute_confirmed_write(conv, text, lang, pending)

        if verdict == "reject":
            # Customer changed mind; check if they supplied *different* replacement info.
            prev_action = str((conv.pending_action_json or {}).get("action_type", ""))
            conv.confirmation_status = "rejected"
            conv.pending_action_json = None
            ds = parser.extract_date_and_slot(text, now=self._now())
            has_new_info = (
                ds.raw_date_found
                or ds.slot is not None
                or parser.extract_pincode(text) is not None
                or (prev_action != "payment_mode" and parser.has_prepaid_intent(text))
                or (prev_action != "rto" and parser.extract_refusal_intent(text) is not None)
            )
            if has_new_info:
                return self._dispatch_reason_handler(conv, text, lang)
            return self._finish_turn(
                conv,
                text,
                templates.ask_change_details(lang),
                next_stage="AWAITING_DETAIL",
                final_outcome=None,
                intent="confirmation_rejected",
                event_type="confirmation_rejected",
                event_summary="Customer rejected pending action before write-back.",
            )

        # Check if customer directly provided updated details without saying "no".
        ds = parser.extract_date_and_slot(text, now=self._now())
        if (
            ds.raw_date_found
            or ds.slot is not None
            or parser.extract_pincode(text) is not None
            or (parser.has_prepaid_intent(text) and conv.reason_code == "COD_NOT_READY")
        ):
            conv.pending_action_json = None
            conv.confirmation_status = "none"
            return self._dispatch_reason_handler(conv, text, lang)

        # Ambiguous confirmation -> stay in AWAITING_CONFIRMATION, do NOT write.
        return self._finish_turn(
            conv,
            text,
            templates.ambiguous_confirmation(lang),
            next_stage="AWAITING_CONFIRMATION",
            final_outcome=conv.final_outcome,
            intent="confirmation_ambiguous",
        )

    def _dispatch_reason_handler(
        self,
        conv: Conversation,
        text: str,
        lang: str,
    ) -> list[str]:
        collected = dict(conv.collected_json or {})
        now = self._now()

        if conv.reason_code in {"CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED"}:
            decision = handlers.handle_reattempt_turn(
                text=text, language=lang, collected=collected, now=now
            )
        elif conv.reason_code == "ADDRESS_ISSUE":
            api_key = self.state.get_tenant_api_key(conv.tenant_id)
            try:
                with self._tms_client_factory(api_key) as client:
                    decision = handlers.handle_address_turn(
                        text=text,
                        language=lang,
                        collected=collected,
                        existing_address=dict(conv.existing_address_json or {}),
                        pincode_checker=lambda pin: (
                            (s := client.check_pincode(pin)).valid,
                            s.serviceable,
                        ),
                    )
            except TmsError as exc:
                shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
                if shipment is not None:
                    self.tracker.mark_human_review(
                        shipment=shipment,
                        conversation_id=conv.id,
                        reason="pincode_check_failed",
                        outcome="NEEDS_HUMAN_REVIEW",
                    )
                self.state.add_event(
                    conversation_id=conv.id,
                    awb=conv.awb,
                    event_type="pincode_check_failed",
                    summary=f"TMS pincode check failed: {exc}",
                )
                return self._finish_turn(
                    conv,
                    text,
                    templates.tms_write_failed(lang),
                    next_stage="NEEDS_HUMAN_REVIEW",
                    final_outcome="NEEDS_HUMAN_REVIEW",
                    intent="tms_error",
                )
        elif conv.reason_code == "COD_NOT_READY":
            decision = handlers.handle_cod_turn(
                text=text,
                language=lang,
                cod_amount=conv.cod_amount,
                collected=collected,
                now=now,
            )
        elif conv.reason_code == "CUSTOMER_REFUSED":
            decision = handlers.handle_rto_turn(
                text=text,
                language=lang,
                collected=collected,
                now=now,
            )
        else:
            decision = handlers.handle_reattempt_turn(
                text=text, language=lang, collected=collected, now=now
            )

        conv.collected_json = decision.collected
        brand_cfg = self._brands.get(conv.brand)
        if decision.pending_action is not None:
            proposed_action = decision.pending_action.action_type
            if proposed_action not in ALLOWED_TMS_ACTIONS or not brand_cfg.allows_action(
                proposed_action
            ):
                conv.pending_action_json = None
                conv.confirmation_status = "none"
                shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
                if shipment is not None:
                    self.tracker.mark_human_review(
                        shipment=shipment,
                        conversation_id=conv.id,
                        reason=f"action_disallowed_by_brand:{proposed_action}",
                        outcome="NEEDS_HUMAN_REVIEW",
                    )
                return self._finish_turn(
                    conv,
                    text,
                    disallowed_action_message(lang, proposed_action, brand_cfg.brand_name),
                    next_stage="NEEDS_HUMAN_REVIEW",
                    final_outcome="NEEDS_HUMAN_REVIEW",
                    intent="brand_action_disallowed",
                    event_type="brand_action_disallowed",
                    event_summary=(
                        f"Blocked disallowed action '{proposed_action}' for brand "
                        f"'{brand_cfg.brand_name}'."
                    ),
                )

        conv.confirmation_status = decision.confirmation_status
        conv.pending_action_json = (
            {
                "action_type": decision.pending_action.action_type,
                "payload": decision.pending_action.payload,
                "summary": decision.pending_action.summary,
            }
            if decision.pending_action is not None
            else None
        )
        return self._finish_turn(
            conv,
            text,
            decision.reply_text,
            next_stage=decision.next_stage,
            final_outcome=conv.final_outcome if decision.next_stage != "RESOLVED" else None,
            intent=decision.intent,
            event_type=decision.event_type,
            event_summary=decision.event_summary,
        )

    def _execute_confirmed_write(
        self,
        conv: Conversation,
        inbound_text: str,
        lang: str,
        pending: dict[str, Any],
    ) -> list[str]:
        action_type = str(pending.get("action_type", ""))
        payload = dict(pending.get("payload", {}))
        brand_cfg = self._brands.get(conv.brand)

        # Strict global allowlist + brand-level action enforcement before any TMS call.
        if action_type not in ALLOWED_TMS_ACTIONS or not brand_cfg.allows_action(action_type):
            conv.pending_action_json = None
            conv.confirmation_status = "none"
            shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
            if shipment is not None:
                self.tracker.mark_human_review(
                    shipment=shipment,
                    conversation_id=conv.id,
                    reason=f"action_blocked:{action_type}",
                    outcome="NEEDS_HUMAN_REVIEW",
                )
            return self._finish_turn(
                conv,
                inbound_text,
                disallowed_action_message(lang, action_type, brand_cfg.brand_name),
                next_stage="NEEDS_HUMAN_REVIEW",
                final_outcome="NEEDS_HUMAN_REVIEW",
                intent="action_blocked",
                event_type="action_blocked",
                event_summary=f"Blocked action '{action_type}' at execution gate.",
            )

        api_key = self.state.get_tenant_api_key(conv.tenant_id)
        idem_key = build_idempotency_key(api_key, conv.awb, action_type, payload)

        # Duplicate-write protection using persistent outbox ledger.
        existing = self.state.get_write_by_key(idem_key)
        if existing is not None and existing.status == "succeeded" and existing.result_json:
            reply = self._format_success_reply(lang, action_type, payload, existing.result_json)
            conv.stage = "RESOLVED"
            conv.confirmation_status = "confirmed"
            conv.final_outcome = _ACTION_OUTCOME_MAP.get(action_type, "NEEDS_HUMAN_REVIEW")
            conv.tms_result_json = existing.result_json
            conv.closed_at = _utcnow()
            shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
            if shipment is not None:
                self.tracker.apply_verified_write(
                    shipment=shipment,
                    conversation_id=conv.id,
                    action_type=action_type,
                    payload=payload,
                    tms_result=existing.result_json,
                )
            return self._finish_turn(
                conv,
                inbound_text,
                reply,
                next_stage="RESOLVED",
                final_outcome=conv.final_outcome,
                intent="write_deduplicated",
            )

        write_rec = self.state.record_write_attempt(
            tenant_id=conv.tenant_id,
            conversation_id=conv.id,
            awb=conv.awb,
            action_type=action_type,
            idempotency_key=idem_key,
            payload=payload,
        )
        try:
            with self._tms_client_factory(api_key) as client:
                if action_type == "reattempt":
                    res = client.schedule_reattempt(
                        conv.awb,
                        payload["date"],
                        payload["slot"],
                        note=payload.get("note", ""),
                        idempotency_key=idem_key,
                    )
                elif action_type == "address":
                    res = client.update_address(
                        conv.awb,
                        line1=payload["line1"],
                        landmark=payload["landmark"],
                        city=payload["city"],
                        pincode=payload["pincode"],
                        verify_serviceability=True,
                        idempotency_key=idem_key,
                    )
                elif action_type == "payment_mode":
                    res = client.switch_to_prepaid(conv.awb, idempotency_key=idem_key)
                elif action_type == "rto":
                    res = client.confirm_rto(
                        conv.awb,
                        payload.get("reason", "Customer refused"),
                        idempotency_key=idem_key,
                    )
                else:
                    raise ValueError(f"Unsupported pending action_type: {action_type}")
        except TmsError as exc:
            self.state.mark_write_failed(
                write_rec,
                status="ambiguous"
                if exc.error_code and "AMBIGUOUS" in exc.error_code
                else "failed",
                error_message=str(exc),
            )
            shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
            if shipment is not None:
                self.tracker.mark_human_review(
                    shipment=shipment,
                    conversation_id=conv.id,
                    reason=f"tms_{action_type}_write_failed",
                    outcome="NEEDS_HUMAN_REVIEW",
                )
            log_event(
                logger,
                logging.ERROR,
                "agent_tms_write_failed",
                conversation_id=conv.id,
                awb=conv.awb,
                action_type=action_type,
                error=str(exc),
            )
            return self._finish_turn(
                conv,
                inbound_text,
                templates.tms_write_failed(lang),
                next_stage="NEEDS_HUMAN_REVIEW",
                final_outcome="NEEDS_HUMAN_REVIEW",
                intent="tms_write_failed",
                event_type="tms_write_failed",
                event_summary=f"TMS {action_type} write failed: {exc}",
            )

        result_dict = res.model_dump(mode="json")
        self.state.mark_write_succeeded(write_rec, result_dict)
        shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
        if shipment is not None:
            self.tracker.apply_verified_write(
                shipment=shipment,
                conversation_id=conv.id,
                action_type=action_type,
                payload=payload,
                tms_result=result_dict,
            )
        conv.confirmation_status = "confirmed"
        conv.tms_result_json = result_dict
        conv.pending_action_json = None
        conv.closed_at = _utcnow()
        outcome = _ACTION_OUTCOME_MAP.get(action_type, "NEEDS_HUMAN_REVIEW")
        reply = self._format_success_reply(lang, action_type, payload, result_dict)
        return self._finish_turn(
            conv,
            inbound_text,
            reply,
            next_stage="RESOLVED",
            final_outcome=outcome,
            intent=f"confirmed_{action_type}",
            event_type="tms_write_succeeded",
            event_summary=f"Confirmed and verified TMS {action_type} ({outcome}).",
        )

    def _handle_opt_out(self, conv: Conversation, inbound_text: str, lang: str) -> list[str]:
        api_key = self.state.get_tenant_api_key(conv.tenant_id)
        idem_key = build_idempotency_key(api_key, conv.awb, "opt_out", {})
        write_rec = self.state.record_write_attempt(
            tenant_id=conv.tenant_id,
            conversation_id=conv.id,
            awb=conv.awb,
            action_type="opt_out",
            idempotency_key=idem_key,
            payload={},
        )
        tms_synced = False
        try:
            with self._tms_client_factory(api_key) as client:
                res = client.opt_out(conv.awb, idempotency_key=idem_key)
            result_dict = res.model_dump(mode="json")
            self.state.mark_write_succeeded(write_rec, result_dict)
            conv.tms_result_json = result_dict
            tms_synced = True
        except TmsError as exc:
            self.state.mark_write_failed(write_rec, status="failed", error_message=str(exc))
            self.state.add_event(
                conversation_id=conv.id,
                awb=conv.awb,
                event_type="opt_out_tms_failed",
                summary=f"Local opt-out enforced; TMS sync failed: {exc}",
            )

        self.state.record_opt_out(
            tenant_id=conv.tenant_id,
            awb=conv.awb,
            trigger_text=inbound_text,
            tms_synced=tms_synced,
        )
        shipment = self.tracker.get_shipment(conv.awb, tenant_id=conv.tenant_id)
        if shipment is not None:
            self.tracker.mark_local_opt_out(
                shipment=shipment,
                conversation_id=conv.id,
                tms_synced=tms_synced,
            )
        conv.pending_action_json = None
        conv.closed_at = _utcnow()
        return self._finish_turn(
            conv,
            inbound_text,
            templates.opt_out_confirmed(lang),
            next_stage="OPTED_OUT",
            final_outcome="OPTED_OUT",
            intent="opt_out",
            event_type="opt_out",
            event_summary=f"Customer opted out (tms_synced={tms_synced}).",
        )

    def _format_success_reply(
        self,
        lang: str,
        action_type: str,
        payload: dict[str, Any],
        result: dict[str, Any],
    ) -> str:
        if action_type == "reattempt":
            return templates.success_reattempt(lang, payload["date"], payload["slot"])
        if action_type == "address":
            return templates.success_address(
                lang,
                payload["line1"],
                payload["landmark"],
                payload["city"],
                payload["pincode"],
            )
        if action_type == "payment_mode":
            return templates.success_prepaid(lang, result.get("payment_link"))
        if action_type == "rto":
            return templates.success_rto(lang)
        return templates.opt_out_confirmed(lang)

    def _apply_output_policy(self, conv: Conversation, text: str) -> str:
        safe_text, blocked = safety.enforce_no_promise_output(
            text,
            fallback_text=templates.no_promise(conv.language),
        )
        if blocked:
            self.state.add_event(
                conversation_id=conv.id,
                awb=conv.awb,
                event_type="output_policy_blocked",
                summary="Blocked outbound text containing an unauthorized promise.",
            )
        return safe_text

    def _finish_turn(
        self,
        conv: Conversation,
        inbound_text: str,
        reply_text: str,
        *,
        next_stage: str,
        final_outcome: str | None,
        intent: str,
        event_type: str | None = None,
        event_summary: str | None = None,
    ) -> list[str]:
        safe_reply = self._apply_output_policy(conv, reply_text)
        conv.stage = next_stage
        conv.final_outcome = final_outcome
        if next_stage in _TERMINAL_SILENT_STAGES and conv.closed_at is None:
            conv.closed_at = _utcnow()
        conv.last_inbound_text = inbound_text
        conv.last_outbound_json = [safe_reply]
        self.state.add_message(
            conversation_id=conv.id,
            direction="outbound",
            sender="bot",
            body=safe_reply,
            language=conv.language,
            intent=intent,
        )
        if event_type and event_summary:
            self.state.add_event(
                conversation_id=conv.id,
                awb=conv.awb,
                event_type=event_type,
                summary=event_summary,
            )
        self.state.commit()
        return [safe_reply]

    def _now(self) -> datetime | None:
        return self._now_fn() if self._now_fn else None
