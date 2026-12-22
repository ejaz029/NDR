"""Resilient HTTPX client for the Dellivery TMS sandbox API.

Handles Bearer authentication, per-key rate limiting (<=30 req/min), HTTP 429
``Retry-After``, exponential backoff with jitter on transient 5xx/timeouts,
paginated NDR polling, deterministic ``Idempotency-Key`` headers, and
state-reconciliation recovery when a write's HTTP response is lost.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.core.logging import log_event
from app.schemas.tms import (
    AddressUpdateRequest,
    NdrStatusFilter,
    PaymentModeRequest,
    ReattemptRequest,
    RtoRequest,
    SandboxNdrRequest,
    TmsErrorBody,
    TmsNdrEvent,
    TmsNdrPage,
    TmsPincodeStatus,
    TmsSandboxTenantResponse,
    TmsShipment,
    TmsWriteResponse,
    WebhookRegisterRequest,
)
from app.tms.exceptions import (
    TmsAmbiguousWriteError,
    TmsAuthError,
    TmsError,
    TmsInvalidResponseError,
    TmsNotFoundError,
    TmsRateLimitError,
    TmsServerError,
    TmsValidationError,
)
from app.tms.idempotency import build_idempotency_key, hash_api_key
from app.tms.pincode_cache import PincodeCache
from app.tms.rate_limiter import PerKeyRateLimiter
from app.tms.reconcile import is_write_applied, write_response_from_shipment
from app.tms.validators import (
    validate_pincode_format,
    validate_reattempt_date,
    validate_slot,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_AMBIGUOUS_HTTP_STATUS_CODES = frozenset({500, 502, 503, 504})
_ModelT = TypeVar("_ModelT", bound=BaseModel)


def parse_retry_after(header_value: str | None, *, now_epoch: float | None = None) -> float | None:
    """Parse an HTTP ``Retry-After`` header (integer/float seconds or HTTP-date)."""
    if not header_value:
        return None
    stripped = header_value.strip()
    try:
        return max(0.0, float(stripped))
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(stripped)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        current = now_epoch if now_epoch is not None else time.time()
        return max(0.0, target.timestamp() - current)
    except (TypeError, ValueError, OverflowError):
        return None


def _extract_error(response: httpx.Response) -> tuple[str | None, str]:
    """Extract ``(code, message)`` from a TMS error response safely."""
    try:
        parsed = TmsErrorBody.model_validate(response.json())
        return parsed.error.code, parsed.error.message
    except (ValueError, ValidationError):
        body = response.text.strip()
        return None, body[:200] if body else response.reason_phrase


class TmsClient:
    """Modular, resilient client for one TMS tenant API key."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        rate_limiter: PerKeyRateLimiter | None = None,
        pincode_cache: PincodeCache | None = None,
        max_retries: int | None = None,
        timeout_seconds: float | None = None,
        retry_base_delay: float | None = None,
        retry_max_delay: float | None = None,
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        random_fn: Callable[[], float] = random.random,
        now_fn: Callable[[], datetime] | None = None,
        settings: Settings | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise TmsAuthError("TMS API key is required.", error_code="MISSING_API_KEY")

        cfg = settings or get_settings()
        self._api_key = cleaned_key
        self._tenant_ref = hash_api_key(cleaned_key)[:12]
        self.base_url = (base_url or cfg.tms_base_url).rstrip("/")
        self.max_retries = max_retries if max_retries is not None else cfg.tms_max_retry_attempts
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else cfg.tms_request_timeout_seconds
        )
        self.retry_base_delay = (
            retry_base_delay if retry_base_delay is not None else cfg.tms_retry_base_delay_seconds
        )
        self.retry_max_delay = (
            retry_max_delay if retry_max_delay is not None else cfg.tms_retry_max_delay_seconds
        )
        self._rate_limiter = rate_limiter or PerKeyRateLimiter(
            max_requests=cfg.tms_rate_limit_per_min,
            window_seconds=60.0,
            sleeper=sleeper,
        )
        self._pincode_cache = pincode_cache or PincodeCache(
            ttl_seconds=cfg.tms_pincode_cache_ttl_seconds,
        )
        self._sleeper = sleeper
        self._random = random_fn
        self._now_fn = now_fn
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout_seconds),
            transport=transport,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Accept": "application/json",
            },
        )

    def __enter__(self) -> TmsClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTPX connection pool."""
        self._client.close()

    @classmethod
    def create_sandbox_tenant(
        cls,
        name: str,
        *,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        transport: httpx.BaseTransport | None = None,
        settings: Settings | None = None,
    ) -> TmsSandboxTenantResponse:
        """Create a disposable sandbox tenant (``POST /v1/sandbox/tenants``)."""
        cfg = settings or get_settings()
        cleaned_name = name.strip()
        if not cleaned_name:
            raise TmsValidationError("Tenant name cannot be empty.", error_code="BAD_TENANT_NAME")
        with httpx.Client(
            base_url=(base_url or cfg.tms_base_url).rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds or cfg.tms_request_timeout_seconds),
            transport=transport,
            headers={"Accept": "application/json"},
        ) as client:
            response = client.post("/v1/sandbox/tenants", json={"name": cleaned_name})
        if response.status_code >= 400:
            raise cls._map_http_error(response)
        return cls._parse_json(response, TmsSandboxTenantResponse)

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def list_ndrs(
        self,
        *,
        status: NdrStatusFilter | None = "open",
        page: int = 1,
        per_page: int = 50,
        awb: str | None = None,
    ) -> TmsNdrPage:
        """Fetch one page of NDR events (``GET /v1/ndr``)."""
        if awb is not None:
            cleaned_awb = awb.strip()
            if not cleaned_awb:
                raise TmsValidationError("AWB cannot be empty.", error_code="BAD_AWB")
            params: dict[str, Any] = {"awb": cleaned_awb}
        else:
            if page < 1:
                raise TmsValidationError("page must be >= 1.", error_code="BAD_PAGE")
            if per_page < 1 or per_page > 100:
                raise TmsValidationError(
                    "per_page must be between 1 and 100.", error_code="BAD_PAGE"
                )
            params = {"page": page, "per_page": per_page}
            if status is not None:
                params["status"] = status

        response = self._request_read("GET", "/v1/ndr", params=params)
        return self._parse_json(response, TmsNdrPage)

    def iter_ndrs(
        self,
        *,
        status: NdrStatusFilter = "open",
        per_page: int = 50,
        max_pages: int | None = None,
    ) -> Iterator[TmsNdrEvent]:
        """Yield NDR events across all pages until ``next_page`` is ``None``."""
        page = 1
        pages_fetched = 0
        seen_pages: set[int] = set()
        while True:
            if page in seen_pages:
                break
            seen_pages.add(page)
            result = self.list_ndrs(status=status, page=page, per_page=per_page)
            yield from result.data
            pages_fetched += 1
            if max_pages is not None and pages_fetched >= max_pages:
                break
            if result.next_page is None:
                break
            page = result.next_page

    def fetch_all_ndrs(
        self,
        *,
        status: NdrStatusFilter = "open",
        per_page: int = 50,
        max_pages: int | None = None,
    ) -> list[TmsNdrEvent]:
        """Fetch all paginated NDR events deduplicated by ``ndr_id``."""
        seen_ids: set[str] = set()
        events: list[TmsNdrEvent] = []
        for event in self.iter_ndrs(status=status, per_page=per_page, max_pages=max_pages):
            if event.ndr_id not in seen_ids:
                seen_ids.add(event.ndr_id)
                events.append(event)
        return events

    def get_shipment(self, awb: str) -> TmsShipment:
        """Fetch shipment snapshot and timeline (``GET /v1/shipments/{awb}``)."""
        cleaned_awb = self._require_awb(awb)
        response = self._request_read("GET", f"/v1/shipments/{cleaned_awb}")
        return self._parse_json(response, TmsShipment)

    def check_pincode(self, pincode: str, *, use_cache: bool = True) -> TmsPincodeStatus:
        """Check pincode validity and serviceability (``GET /v1/pincodes/{pincode}``)."""
        cleaned = pincode.strip()
        if not cleaned:
            raise TmsValidationError("Pincode cannot be empty.", error_code="BAD_PINCODE_FORMAT")
        if use_cache:
            cached = self._pincode_cache.get(cleaned)
            if cached is not None:
                return cached
        response = self._request_read("GET", f"/v1/pincodes/{cleaned}")
        parsed = self._parse_json(response, TmsPincodeStatus)
        if use_cache:
            self._pincode_cache.set(parsed)
        return parsed

    # ------------------------------------------------------------------
    # Write operations (idempotent + reconcile-before-retry)
    # ------------------------------------------------------------------

    def schedule_reattempt(
        self,
        awb: str,
        target_date: date | str,
        slot: str,
        *,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> TmsWriteResponse:
        """Schedule a delivery re-attempt after deterministic IST date/slot validation."""
        cleaned_awb = self._require_awb(awb)
        now = self._now_fn() if self._now_fn else None
        valid_date = validate_reattempt_date(target_date, now=now)
        valid_slot = validate_slot(slot)
        payload = ReattemptRequest(
            date=valid_date.isoformat(),
            slot=valid_slot,  # type: ignore[arg-type]
            note=note.strip(),
        ).model_dump()
        return self._execute_idempotent_write(
            awb=cleaned_awb,
            action_type="reattempt",
            path=f"/v1/shipments/{cleaned_awb}/reattempt",
            payload=payload,
            idempotency_key=idempotency_key,
        )

    def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        verify_serviceability: bool = True,
        idempotency_key: str | None = None,
    ) -> TmsWriteResponse:
        """Update shipment delivery address after pincode format and serviceability checks."""
        cleaned_awb = self._require_awb(awb)
        valid_pincode = validate_pincode_format(pincode)
        if verify_serviceability:
            status = self.check_pincode(valid_pincode)
            if not status.valid:
                raise TmsValidationError(
                    f"Pincode '{valid_pincode}' is invalid according to TMS.",
                    error_code="INVALID_PINCODE",
                )
            if not status.serviceable:
                raise TmsValidationError(
                    f"Pincode '{valid_pincode}' is not serviceable.",
                    error_code="UNSERVICEABLE_PINCODE",
                )
        try:
            payload = AddressUpdateRequest(
                line1=line1.strip(),
                landmark=landmark.strip(),
                city=city.strip(),
                pincode=valid_pincode,
            ).model_dump()
        except ValidationError as exc:
            raise TmsValidationError(
                f"Invalid address payload: {exc.errors()[0]['msg']}",
                error_code="BAD_ADDRESS",
            ) from exc
        return self._execute_idempotent_write(
            awb=cleaned_awb,
            action_type="address",
            path=f"/v1/shipments/{cleaned_awb}/address",
            payload=payload,
            idempotency_key=idempotency_key,
        )

    def switch_to_prepaid(
        self,
        awb: str,
        *,
        idempotency_key: str | None = None,
    ) -> TmsWriteResponse:
        """Switch a COD shipment to prepaid (``POST /v1/shipments/{awb}/payment-mode``)."""
        cleaned_awb = self._require_awb(awb)
        payload = PaymentModeRequest(mode="prepaid").model_dump()
        return self._execute_idempotent_write(
            awb=cleaned_awb,
            action_type="payment_mode",
            path=f"/v1/shipments/{cleaned_awb}/payment-mode",
            payload=payload,
            idempotency_key=idempotency_key,
        )

    def confirm_rto(
        self,
        awb: str,
        reason: str,
        *,
        idempotency_key: str | None = None,
    ) -> TmsWriteResponse:
        """Confirm Return-to-Origin (``POST /v1/shipments/{awb}/rto``)."""
        cleaned_awb = self._require_awb(awb)
        try:
            payload = RtoRequest(reason=reason.strip()).model_dump()
        except ValidationError as exc:
            raise TmsValidationError("RTO reason cannot be empty.", error_code="BAD_RTO") from exc
        return self._execute_idempotent_write(
            awb=cleaned_awb,
            action_type="rto",
            path=f"/v1/shipments/{cleaned_awb}/rto",
            payload=payload,
            idempotency_key=idempotency_key,
        )

    def opt_out(
        self,
        awb: str,
        *,
        idempotency_key: str | None = None,
    ) -> TmsWriteResponse:
        """Permanently opt out customer messages for a shipment."""
        cleaned_awb = self._require_awb(awb)
        return self._execute_idempotent_write(
            awb=cleaned_awb,
            action_type="opt_out",
            path=f"/v1/shipments/{cleaned_awb}/opt-out",
            payload={},
            idempotency_key=idempotency_key,
        )

    def register_webhook(self, url: str) -> dict[str, Any]:
        """Register webhook URL for ``ndr.created`` events (``POST /v1/webhooks``)."""
        try:
            payload = WebhookRegisterRequest(url=url.strip()).model_dump()
        except ValidationError as exc:
            raise TmsValidationError("Webhook URL cannot be empty.", error_code="BAD_URL") from exc
        self._rate_limiter.acquire(self._api_key)
        response = self._client.post("/v1/webhooks", json=payload)
        if response.status_code >= 400:
            raise self._map_http_error(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise TmsInvalidResponseError("Invalid JSON from /v1/webhooks.") from exc
        if not isinstance(data, dict):
            raise TmsInvalidResponseError("Expected JSON object from /v1/webhooks.")
        return data

    def create_sandbox_ndr(
        self,
        reason_code: str,
        *,
        language: str | None = None,
        customer_name: str | None = None,
    ) -> TmsNdrEvent:
        """Create a fresh synthetic NDR in the sandbox (``POST /v1/sandbox/ndr``)."""
        payload = SandboxNdrRequest(
            reason_code=reason_code.strip(),
            language=language,
            customer_name=customer_name,
        ).model_dump(exclude_none=True)
        self._rate_limiter.acquire(self._api_key)
        response = self._client.post("/v1/sandbox/ndr", json=payload)
        if response.status_code >= 400:
            raise self._map_http_error(response)
        return self._parse_json(response, TmsNdrEvent)

    # ------------------------------------------------------------------
    # Internal resilient transport & recovery helpers
    # ------------------------------------------------------------------

    def _request_read(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        last_error: TmsError | None = None
        for attempt in range(self.max_retries):
            self._rate_limiter.acquire(self._api_key)
            log_event(
                logger,
                logging.DEBUG,
                "tms_request",
                tenant=self._tenant_ref,
                method=method,
                path=path,
                attempt=attempt + 1,
            )
            try:
                response = self._client.request(method, path, params=params)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = TmsServerError(
                    f"Transport error on {method} {path}: {type(exc).__name__}",
                    error_code="TRANSPORT_ERROR",
                )
                if attempt + 1 >= self.max_retries:
                    break
                delay = self._backoff_delay(attempt)
                log_event(
                    logger,
                    logging.WARNING,
                    "tms_read_retry",
                    tenant=self._tenant_ref,
                    path=path,
                    attempt=attempt + 1,
                    delay_seconds=round(delay, 3),
                    reason=type(exc).__name__,
                )
                self._sleeper(delay)
                continue

            if response.status_code < 400:
                return response

            if response.status_code not in _RETRYABLE_STATUS_CODES:
                raise self._map_http_error(response)

            retry_after = parse_retry_after(response.headers.get("Retry-After"))
            last_error = self._map_http_error(response, retry_after=retry_after)
            if response.status_code == 429 and retry_after is not None:
                self._rate_limiter.penalize(self._api_key, retry_after)

            if attempt + 1 >= self.max_retries:
                break
            delay = self._backoff_delay(attempt, retry_after=retry_after)
            log_event(
                logger,
                logging.WARNING,
                "tms_read_retry",
                tenant=self._tenant_ref,
                path=path,
                status_code=response.status_code,
                attempt=attempt + 1,
                delay_seconds=round(delay, 3),
            )
            self._sleeper(delay)

        assert last_error is not None
        raise last_error

    def _execute_idempotent_write(
        self,
        *,
        awb: str,
        action_type: str,
        path: str,
        payload: Mapping[str, Any],
        idempotency_key: str | None = None,
    ) -> TmsWriteResponse:
        key = idempotency_key or build_idempotency_key(
            self._api_key,
            awb,
            action_type,
            payload,
        )
        key_prefix = key[:16]
        headers = {"Idempotency-Key": key}
        last_error: TmsError | None = None

        for attempt in range(self.max_retries):
            self._rate_limiter.acquire(self._api_key)
            log_event(
                logger,
                logging.INFO,
                "tms_write_attempt",
                tenant=self._tenant_ref,
                awb=awb,
                action_type=action_type,
                idempotency_key_prefix=key_prefix,
                attempt=attempt + 1,
            )
            ambiguous = False
            retry_after: float | None = None
            try:
                response = self._client.post(path, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                ambiguous = True
                last_error = TmsAmbiguousWriteError(
                    f"Write outcome uncertain on {path}: {type(exc).__name__}",
                    error_code="AMBIGUOUS_TIMEOUT",
                )
            else:
                if response.status_code < 400:
                    parsed = self._parse_json(response, TmsWriteResponse)
                    log_event(
                        logger,
                        logging.INFO,
                        "tms_write_succeeded",
                        tenant=self._tenant_ref,
                        awb=awb,
                        action_type=action_type,
                        idempotency_key_prefix=key_prefix,
                        status_code=response.status_code,
                    )
                    return parsed

                if response.status_code not in _RETRYABLE_STATUS_CODES:
                    raise self._map_http_error(response)

                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                if response.status_code == 429:
                    if retry_after is not None:
                        self._rate_limiter.penalize(self._api_key, retry_after)
                    last_error = self._map_http_error(response, retry_after=retry_after)
                elif response.status_code in _AMBIGUOUS_HTTP_STATUS_CODES:
                    ambiguous = True
                    code, msg = _extract_error(response)
                    last_error = TmsAmbiguousWriteError(
                        msg,
                        status_code=response.status_code,
                        error_code=code or "AMBIGUOUS_SERVER_ERROR",
                    )

            if ambiguous:
                recovered = self._try_reconcile(awb, action_type, payload, key_prefix)
                if recovered is not None:
                    return recovered

            if attempt + 1 >= self.max_retries:
                break

            delay = self._backoff_delay(attempt, retry_after=retry_after)
            log_event(
                logger,
                logging.WARNING,
                "tms_write_retry",
                tenant=self._tenant_ref,
                awb=awb,
                action_type=action_type,
                idempotency_key_prefix=key_prefix,
                attempt=attempt + 1,
                delay_seconds=round(delay, 3),
                ambiguous=ambiguous,
            )
            self._sleeper(delay)

        assert last_error is not None
        if isinstance(last_error, TmsRateLimitError):
            raise last_error
        raise TmsAmbiguousWriteError(
            f"Write {action_type} for {awb} could not be confirmed after "
            f"{self.max_retries} attempts: {last_error.message}",
            status_code=last_error.status_code,
            error_code=last_error.error_code or "AMBIGUOUS_WRITE",
        ) from last_error

    def _try_reconcile(
        self,
        awb: str,
        action_type: str,
        payload: Mapping[str, Any],
        key_prefix: str,
    ) -> TmsWriteResponse | None:
        """Read shipment state after an ambiguous write before ever retrying."""
        log_event(
            logger,
            logging.WARNING,
            "tms_write_reconciling",
            tenant=self._tenant_ref,
            awb=awb,
            action_type=action_type,
            idempotency_key_prefix=key_prefix,
        )
        try:
            shipment = self.get_shipment(awb)
        except TmsError as exc:
            log_event(
                logger,
                logging.WARNING,
                "tms_write_reconcile_failed",
                tenant=self._tenant_ref,
                awb=awb,
                action_type=action_type,
                idempotency_key_prefix=key_prefix,
                error=str(exc),
            )
            return None

        if is_write_applied(action_type, payload, shipment):
            log_event(
                logger,
                logging.INFO,
                "tms_write_recovered",
                tenant=self._tenant_ref,
                awb=awb,
                action_type=action_type,
                idempotency_key_prefix=key_prefix,
            )
            return write_response_from_shipment(shipment)

        return None

    def _backoff_delay(self, attempt: int, *, retry_after: float | None = None) -> float:
        if retry_after is not None:
            return min(max(retry_after, 0.0), max(self.retry_max_delay, retry_after))
        exp = min(self.retry_base_delay * (2**attempt), self.retry_max_delay)
        jitter = exp * 0.25 * self._random()
        return exp + jitter

    @staticmethod
    def _require_awb(awb: str) -> str:
        cleaned = awb.strip()
        if not cleaned:
            raise TmsValidationError("AWB cannot be empty.", error_code="BAD_AWB")
        return cleaned

    @staticmethod
    def _map_http_error(
        response: httpx.Response,
        *,
        retry_after: float | None = None,
    ) -> TmsError:
        code, message = _extract_error(response)
        sc = response.status_code
        if sc in (401, 403):
            return TmsAuthError(message, status_code=sc, error_code=code)
        if sc == 404:
            return TmsNotFoundError(message, status_code=sc, error_code=code)
        if sc in (400, 422):
            return TmsValidationError(message, status_code=sc, error_code=code)
        if sc == 429:
            return TmsRateLimitError(
                message,
                status_code=sc,
                error_code=code,
                retry_after=retry_after,
            )
        return TmsServerError(message, status_code=sc, error_code=code)

    @staticmethod
    def _parse_json(response: httpx.Response, model: type[_ModelT]) -> _ModelT:
        try:
            payload = response.json()
        except ValueError as exc:
            raise TmsInvalidResponseError(
                f"TMS returned invalid JSON ({response.status_code}).",
                status_code=response.status_code,
                error_code="INVALID_JSON",
            ) from exc
        try:
            return model.model_validate(payload)
        except ValidationError as exc:
            raise TmsInvalidResponseError(
                f"TMS response schema mismatch: {exc.errors()[0]['msg']}",
                status_code=response.status_code,
                error_code="SCHEMA_MISMATCH",
            ) from exc
