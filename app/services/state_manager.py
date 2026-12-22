"""Persistent state manager backing the M3 conversation agent."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import KeyVault
from app.core.logging import redact_text, redact_value
from app.models.conversation import (
    Conversation,
    ConversationEvent,
    ConversationMessage,
    OptOutRecord,
    ProcessedWrite,
    Tenant,
)
from app.schemas.tms import TmsNdrEvent
from app.tms.idempotency import hash_api_key


def _utcnow() -> datetime:
    return datetime.now(UTC)


class StateManager:
    """Encapsulates all database persistence for tenants, conversations, and writes."""

    def __init__(self, session: Session, vault: KeyVault) -> None:
        self.session = session
        self.vault = vault

    def _supports_for_update(self) -> bool:
        bind = self.session.get_bind()
        return bind.dialect.name != "sqlite"

    def upsert_tenant(self, tms_api_key: str) -> Tenant:
        """Return existing tenant for ``tms_api_key`` or create one with encrypted key."""
        key_hash = hash_api_key(tms_api_key.strip())
        stmt = select(Tenant).where(Tenant.tms_key_hash == key_hash)
        tenant = self.session.execute(stmt).scalar_one_or_none()
        encrypted = self.vault.encrypt(tms_api_key.strip())
        if tenant is None:
            tenant = Tenant(tms_key_hash=key_hash, tms_key_enc=encrypted)
            self.session.add(tenant)
            self.session.flush()
        else:
            tenant.tms_key_enc = encrypted
            self.session.flush()
        return tenant

    def get_tenant_api_key(self, tenant_id: str) -> str:
        """Decrypt the stored TMS API key for a tenant."""
        tenant = self.session.get(Tenant, tenant_id)
        if tenant is None:
            raise LookupError(f"Tenant {tenant_id} not found.")
        return self.vault.decrypt(tenant.tms_key_enc)

    def create_conversation(
        self,
        *,
        tenant_id: str,
        ndr: TmsNdrEvent,
        initial_language: str,
    ) -> Conversation:
        """Create and persist a new conversation initialized from a TMS NDR event."""
        conv = Conversation(
            tenant_id=tenant_id,
            awb=ndr.awb,
            ndr_id=ndr.ndr_id,
            reason_code=ndr.reason_code,
            courier_remark=ndr.courier_remark,
            brand=ndr.brand,
            payment_mode=ndr.payment_mode,
            cod_amount=ndr.cod_amount,
            customer_name=ndr.customer.name,
            preferred_language=ndr.customer.preferred_language,
            city=ndr.address.city,
            existing_address_json=ndr.address.model_dump(),
            language=initial_language,
            stage="AWAITING_INITIAL_REPLY",
            collected_json={},
            pending_action_json=None,
            confirmation_status="none",
            reminder_count=0,
        )
        self.session.add(conv)
        self.session.flush()
        return conv

    def get_conversation(self, conversation_id: str, *, lock: bool = False) -> Conversation | None:
        """Fetch a conversation by ID, using ``FOR UPDATE`` on PostgreSQL when locking."""
        stmt = select(Conversation).where(Conversation.id == conversation_id)
        if lock and self._supports_for_update():
            stmt = stmt.with_for_update()
        return self.session.execute(stmt).scalar_one_or_none()

    def is_opted_out(self, tenant_id: str, awb: str) -> bool:
        """Return whether ``(tenant_id, awb)`` has already opted out."""
        stmt = select(OptOutRecord).where(
            OptOutRecord.tenant_id == tenant_id,
            OptOutRecord.awb == awb,
        )
        return self.session.execute(stmt).scalar_one_or_none() is not None

    def record_opt_out(
        self,
        *,
        tenant_id: str,
        awb: str,
        trigger_text: str,
        tms_synced: bool,
    ) -> OptOutRecord:
        """Persist or update a permanent opt-out record."""
        stmt = select(OptOutRecord).where(
            OptOutRecord.tenant_id == tenant_id,
            OptOutRecord.awb == awb,
        )
        record = self.session.execute(stmt).scalar_one_or_none()
        if record is None:
            record = OptOutRecord(
                tenant_id=tenant_id,
                awb=awb,
                trigger_redacted=redact_text(trigger_text)[:200],
                tms_synced=tms_synced,
            )
            self.session.add(record)
        else:
            record.tms_synced = record.tms_synced or tms_synced
        self.session.flush()
        return record

    def add_message(
        self,
        *,
        conversation_id: str,
        direction: str,
        sender: str,
        body: str,
        language: str,
        intent: str | None = None,
    ) -> ConversationMessage:
        """Append a message with both display text and PII-redacted copy."""
        msg = ConversationMessage(
            conversation_id=conversation_id,
            direction=direction,
            sender=sender,
            body=body,
            body_redacted=redact_text(body),
            language=language,
            intent=intent,
        )
        self.session.add(msg)
        self.session.flush()
        return msg

    def list_messages(self, conversation_id: str) -> list[ConversationMessage]:
        """Return all persisted messages for a conversation in chronological order."""
        stmt = (
            select(ConversationMessage)
            .where(ConversationMessage.conversation_id == conversation_id)
            .order_by(ConversationMessage.id.asc())
        )
        return list(self.session.execute(stmt).scalars().all())

    def add_event(
        self,
        *,
        conversation_id: str,
        awb: str,
        event_type: str,
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> ConversationEvent:
        """Append a PII-redacted audit event to the conversation timeline."""
        safe_meta = redact_value(metadata or {})
        event = ConversationEvent(
            conversation_id=conversation_id,
            awb=awb,
            event_type=event_type,
            summary=redact_text(summary),
            metadata_json=safe_meta if isinstance(safe_meta, dict) else {},
        )
        self.session.add(event)
        self.session.flush()
        return event

    def list_events(self, conversation_id: str) -> list[ConversationEvent]:
        """Return ordered timeline events for a conversation."""
        stmt = (
            select(ConversationEvent)
            .where(ConversationEvent.conversation_id == conversation_id)
            .order_by(ConversationEvent.id.asc())
        )
        return list(self.session.execute(stmt).scalars().all())

    def get_write_by_key(self, idempotency_key: str) -> ProcessedWrite | None:
        """Look up an existing TMS write ledger record by idempotency key."""
        stmt = select(ProcessedWrite).where(ProcessedWrite.idempotency_key == idempotency_key)
        return self.session.execute(stmt).scalar_one_or_none()

    def record_write_attempt(
        self,
        *,
        tenant_id: str,
        conversation_id: str,
        awb: str,
        action_type: str,
        idempotency_key: str,
        payload: dict[str, Any],
    ) -> ProcessedWrite:
        """Create a pending write record if one does not already exist."""
        existing = self.get_write_by_key(idempotency_key)
        if existing is not None:
            return existing
        record = ProcessedWrite(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            awb=awb,
            action_type=action_type,
            idempotency_key=idempotency_key,
            payload_json=payload,
            status="pending",
        )
        self.session.add(record)
        self.session.flush()
        return record

    def mark_write_succeeded(
        self,
        record: ProcessedWrite,
        result: dict[str, Any],
    ) -> ProcessedWrite:
        """Persist verified success for a TMS write."""
        record.status = "succeeded"
        record.result_json = result
        record.error_message = None
        record.updated_at = _utcnow()
        self.session.flush()
        return record

    def mark_write_failed(
        self,
        record: ProcessedWrite,
        *,
        status: str,
        error_message: str,
    ) -> ProcessedWrite:
        """Persist ambiguous or failed status for a TMS write."""
        record.status = status
        record.error_message = redact_text(error_message)[:500]
        record.updated_at = _utcnow()
        self.session.flush()
        return record

    def commit(self) -> None:
        """Commit the current database transaction."""
        self.session.commit()

    def rollback(self) -> None:
        """Roll back the current database transaction."""
        self.session.rollback()
