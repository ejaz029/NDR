"""Mocked integration tests for TmsClient covering success and failure paths."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.tms.client import TmsClient
from app.tms.exceptions import (
    TmsAmbiguousWriteError,
    TmsAuthError,
    TmsInvalidResponseError,
    TmsNotFoundError,
    TmsRateLimitError,
    TmsServerError,
    TmsValidationError,
)
from app.tms.idempotency import build_idempotency_key
from app.tms.rate_limiter import PerKeyRateLimiter

FIXED_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # Monday IST


def _sample_ndr(ndr_id: str = "NDR001", awb: str = "DLV001") -> dict[str, Any]:
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": "Wakefit",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off, no answer at door",
        "attempt_no": 1,
        "attempted_at": "2026-12-21T08:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": 499,
        "customer": {"name": "Test Buyer", "phone": "9000000001", "preferred_language": "en"},
        "address": {"line1": "10, Test Street", "city": "Mumbai", "pincode": "400021"},
        "items": [{"sku": "SKU1", "name": "Pillow", "qty": 1}],
    }


def _sample_shipment(
    awb: str = "DLV001",
    *,
    status: str = "NDR",
    payment_mode: str = "COD",
    opted_out: bool = False,
    next_attempt: dict[str, str] | None = None,
    address: dict[str, Any] | None = None,
    payment_link: str | None = None,
) -> dict[str, Any]:
    return {
        "awb": awb,
        "brand": "Wakefit",
        "status": status,
        "payment_mode": payment_mode,
        "cod_amount": 499,
        "address": address
        or {"line1": "10, Test Street", "city": "Mumbai", "pincode": "400021"},
        "next_attempt": next_attempt,
        "opted_out": opted_out,
        "payment_link": payment_link,
        "timeline": [
            {
                "at": "2026-12-21T08:00:00.000Z",
                "event": "DELIVERY_FAILED",
                "detail": "CUSTOMER_NOT_REACHABLE",
            }
        ],
    }


def _sample_write_resp(
    awb: str = "DLV001",
    *,
    status: str = "REATTEMPT_SCHEDULED",
    payment_mode: str = "COD",
    opted_out: bool = False,
    next_attempt: dict[str, str] | None = None,
    address: dict[str, Any] | None = None,
    payment_link: str | None = None,
) -> dict[str, Any]:
    return {
        "awb": awb,
        "status": status,
        "next_attempt": next_attempt,
        "address": address
        or {"line1": "10, Test Street", "city": "Mumbai", "pincode": "400021"},
        "payment_mode": payment_mode,
        "payment_link": payment_link,
        "opted_out": opted_out,
    }


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _make_client(
    handler: Any,
    *,
    api_key: str = "test-api-key",
    max_retries: int = 3,
    sleeps: list[float] | None = None,
) -> TmsClient:
    clock = _FakeClock()
    sleep_fn = sleeps.append if sleeps is not None else clock.sleep

    def _advancing_sleep(seconds: float) -> None:
        clock.now += seconds
        sleep_fn(seconds) if sleeps is not None else clock.sleeps.append(seconds)

    limiter = PerKeyRateLimiter(
        max_requests=30,
        window_seconds=60.0,
        clock=clock.time,
        sleeper=_advancing_sleep,
    )
    return TmsClient(
        api_key,
        base_url="https://tms.example.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=limiter,
        max_retries=max_retries,
        retry_base_delay=0.5,
        retry_max_delay=5.0,
        sleeper=_advancing_sleep,
        random_fn=lambda: 0.0,
        now_fn=lambda: FIXED_NOW,
    )


def test_missing_api_key_raises_auth_error() -> None:
    with pytest.raises(TmsAuthError):
        TmsClient("   ")


def test_create_sandbox_tenant() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/sandbox/tenants"
        assert "authorization" not in request.headers
        return httpx.Response(
            201,
            json={"tenant_id": "t123", "api_key": "tok_sandbox", "ndr_events": 2000},
        )

    tenant = TmsClient.create_sandbox_tenant(
        "demo",
        base_url="https://tms.example.test",
        transport=httpx.MockTransport(handler),
    )
    assert tenant.tenant_id == "t123"
    assert tenant.ndr_events == 2000


def test_auth_failure_does_not_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers["authorization"] == "Bearer bad-key"
        return httpx.Response(
            401,
            json={"error": {"code": "UNAUTHORIZED", "message": "Missing or invalid API key"}},
        )

    with _make_client(handler, api_key="bad-key") as client, pytest.raises(TmsAuthError) as exc:
        client.get_shipment("DLV001")
    assert calls == 1
    assert exc.value.status_code == 401
    assert exc.value.error_code == "UNAUTHORIZED"


def test_not_found_raises_typed_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"code": "NOT_FOUND", "message": "Shipment not found"}},
        )

    with _make_client(handler) as client, pytest.raises(TmsNotFoundError):
        client.get_shipment("DLV999")


def test_read_retries_500_with_exponential_backoff() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "boom"}})
        return httpx.Response(200, json=_sample_shipment())

    with _make_client(handler, max_retries=4, sleeps=sleeps) as client:
        shipment = client.get_shipment("DLV001")
    assert shipment.awb == "DLV001"
    assert calls == 3
    assert sleeps == [0.5, 1.0]


def test_read_exhausts_500_retries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"code": "UNAVAILABLE", "message": "down"}})

    with _make_client(handler, max_retries=2) as client, pytest.raises(TmsServerError):
        client.get_shipment("DLV001")


def test_read_honors_429_retry_after() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "9"},
                json={"error": {"code": "RATE_LIMITED", "message": "Too many requests"}},
            )
        return httpx.Response(200, json=_sample_shipment())

    with _make_client(handler, max_retries=3, sleeps=sleeps) as client:
        shipment = client.get_shipment("DLV001")
    assert shipment.awb == "DLV001"
    assert sleeps[0] == 9.0


def test_rate_limit_exhaustion_raises_typed_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "1"},
            json={"error": {"code": "RATE_LIMITED", "message": "slow down"}},
        )

    with _make_client(handler, max_retries=2) as client, pytest.raises(TmsRateLimitError):
        client.get_shipment("DLV001")


def test_pagination_fetches_all_pages_and_deduplicates() -> None:
    pages = {
        "1": {
            "data": [_sample_ndr("NDR1", "AWB1"), _sample_ndr("NDR2", "AWB2")],
            "page": 1,
            "per_page": 2,
            "total": 3,
            "next_page": 2,
        },
        "2": {
            "data": [_sample_ndr("NDR2", "AWB2"), _sample_ndr("NDR3", "AWB3")],
            "page": 2,
            "per_page": 2,
            "total": 3,
            "next_page": None,
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/ndr"
        assert request.url.params["status"] == "open"
        return httpx.Response(200, json=pages[request.url.params["page"]])

    with _make_client(handler) as client:
        events = client.fetch_all_ndrs(status="open", per_page=2)
    assert [e.ndr_id for e in events] == ["NDR1", "NDR2", "NDR3"]


def test_list_ndrs_by_awb() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["awb"] == "AWB77"
        return httpx.Response(200, json={"data": [_sample_ndr("NDR77", "AWB77")]})

    with _make_client(handler) as client:
        page = client.list_ndrs(awb="AWB77")
    assert len(page.data) == 1
    assert page.data[0].awb == "AWB77"


def test_pincode_serviceability_and_caching() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        pin = request.url.path.rsplit("/", 1)[-1]
        if pin == "400021":
            return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": True})
        if pin == "999999":
            return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": False})
        return httpx.Response(200, json={"pincode": pin, "valid": False, "serviceable": False})

    with _make_client(handler) as client:
        s1 = client.check_pincode("400021")
        s2 = client.check_pincode("400021")  # served from cache
        s3 = client.check_pincode("999999")
        s4 = client.check_pincode("40002")
    assert s1.valid is True and s1.serviceable is True
    assert s2 == s1
    assert calls == 3  # 400021 cached
    assert s3.valid is True and s3.serviceable is False
    assert s4.valid is False and s4.serviceable is False


def test_update_address_rejects_bad_and_unserviceable_pincode_before_post() -> None:
    post_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_called
        if request.method == "POST":
            post_called = True
        return httpx.Response(200, json={"pincode": "999999", "valid": True, "serviceable": False})

    with _make_client(handler) as client:
        with pytest.raises(TmsValidationError) as fmt_exc:
            client.update_address(
                "DLV001", line1="Flat 1", landmark="ATM", city="Mumbai", pincode="40002"
            )
        assert fmt_exc.value.error_code == "BAD_PINCODE_FORMAT"

        with pytest.raises(TmsValidationError) as svc_exc:
            client.update_address(
                "DLV001", line1="Flat 1", landmark="ATM", city="Mumbai", pincode="999999"
            )
        assert svc_exc.value.error_code == "UNSERVICEABLE_PINCODE"

    assert post_called is False


def test_all_shipment_write_operations_send_idempotency_keys() -> None:
    seen_headers: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/pincodes/400021":
            return httpx.Response(
                200, json={"pincode": "400021", "valid": True, "serviceable": True}
            )
        if request.method == "POST":
            seen_headers.append((request.url.path, request.headers.get("idempotency-key", "")))
            if request.url.path.endswith("/reattempt"):
                return httpx.Response(
                    200,
                    json=_sample_write_resp(next_attempt={"date": "2026-12-22", "slot": "morning"}),
                )
            if request.url.path.endswith("/address"):
                return httpx.Response(
                    200,
                    json=_sample_write_resp(
                        address={
                            "line1": "Flat 302",
                            "landmark": "SBI ATM",
                            "city": "Mumbai",
                            "pincode": "400021",
                        }
                    ),
                )
            if request.url.path.endswith("/payment-mode"):
                return httpx.Response(
                    200,
                    json=_sample_write_resp(
                        payment_mode="PREPAID_PENDING",
                        payment_link="https://pay.dellivery.example/DLV001",
                    ),
                )
            if request.url.path.endswith("/rto"):
                return httpx.Response(200, json=_sample_write_resp(status="RTO_CONFIRMED"))
            if request.url.path.endswith("/opt-out"):
                return httpx.Response(200, json=_sample_write_resp(opted_out=True))
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with _make_client(handler) as client:
        r1 = client.schedule_reattempt("DLV001", "2026-12-22", "morning", note="ok")
        r2 = client.update_address(
            "DLV001", line1="Flat 302", landmark="SBI ATM", city="Mumbai", pincode="400021"
        )
        r3 = client.switch_to_prepaid("DLV001")
        r4 = client.confirm_rto("DLV001", "Customer refused")
        r5 = client.opt_out("DLV001")

    assert r1.status == "REATTEMPT_SCHEDULED"
    assert r2.address.pincode == "400021"
    assert r3.payment_mode == "PREPAID_PENDING"
    assert r4.status == "RTO_CONFIRMED"
    assert r5.opted_out is True
    assert len(seen_headers) == 5
    assert all(key.startswith("ndr-") for _, key in seen_headers)
    assert len({key for _, key in seen_headers}) == 5


def test_deterministic_idempotency_key_prevents_duplicates() -> None:
    payload = {"date": "2026-12-22", "slot": "morning", "note": "retry"}
    k1 = build_idempotency_key("tenant-a", "DLV001", "reattempt", payload)
    k2 = build_idempotency_key("tenant-a", "DLV001", "reattempt", dict(payload))
    k_diff_slot = build_idempotency_key(
        "tenant-a", "DLV001", "reattempt", {**payload, "slot": "evening"}
    )
    k_diff_tenant = build_idempotency_key("tenant-b", "DLV001", "reattempt", payload)
    assert k1 == k2
    assert k1 != k_diff_slot
    assert k1 != k_diff_tenant
    assert "tenant-a" not in k1


def test_ambiguous_timeout_reconciles_without_duplicate_post() -> None:
    post_calls = 0
    get_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls, get_calls
        if request.method == "POST":
            post_calls += 1
            raise httpx.ReadTimeout("response lost after server commit")
        get_calls += 1
        # Simulate TMS already committed the re-attempt
        return httpx.Response(
            200,
            json=_sample_shipment(
                status="REATTEMPT_SCHEDULED",
                next_attempt={"date": "2026-12-22", "slot": "afternoon"},
            ),
        )

    with _make_client(handler, max_retries=3) as client:
        result = client.schedule_reattempt("DLV001", "2026-12-22", "afternoon")

    assert post_calls == 1  # NO blind retry / NO double-booking!
    assert get_calls == 1
    assert result.status == "REATTEMPT_SCHEDULED"
    assert result.next_attempt is not None
    assert result.next_attempt.slot == "afternoon"


def test_ambiguous_500_reconciles_prepaid_pending() -> None:
    post_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        if request.method == "POST":
            post_calls += 1
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "oops"}})
        return httpx.Response(
            200,
            json=_sample_shipment(
                payment_mode="PREPAID_PENDING",
                payment_link="https://pay.dellivery.example/DLV001",
            ),
        )

    with _make_client(handler, max_retries=3) as client:
        result = client.switch_to_prepaid("DLV001")

    assert post_calls == 1
    assert result.payment_mode == "PREPAID_PENDING"
    assert result.payment_link == "https://pay.dellivery.example/DLV001"


def test_ambiguous_write_retries_with_same_key_when_not_applied() -> None:
    keys: list[str] = []
    post_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        if request.method == "POST":
            post_calls += 1
            keys.append(request.headers["idempotency-key"])
            if post_calls == 1:
                raise httpx.ReadTimeout("dropped before commit")
            return httpx.Response(
                200,
                json=_sample_write_resp(status="RTO_CONFIRMED"),
            )
        # First reconcile shows still NDR (not applied yet)
        return httpx.Response(200, json=_sample_shipment(status="NDR"))

    with _make_client(handler, max_retries=3) as client:
        result = client.confirm_rto("DLV001", "Never ordered")

    assert post_calls == 2
    assert keys[0] == keys[1]  # Exact same Idempotency-Key reused!
    assert result.status == "RTO_CONFIRMED"


def test_ambiguous_write_raises_when_unconfirmed_after_retries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("always drops")
        return httpx.Response(200, json=_sample_shipment(status="NDR"))

    with _make_client(handler, max_retries=2) as client, pytest.raises(TmsAmbiguousWriteError):
        client.opt_out("DLV001")


def test_invalid_date_and_slot_fail_locally_without_http_call() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    with _make_client(handler) as client:
        with pytest.raises(TmsValidationError):
            client.schedule_reattempt("DLV001", "2026-12-20", "morning")
        with pytest.raises(TmsValidationError):
            client.schedule_reattempt("DLV001", "2026-12-22", "night")
    assert calls == 0


def test_invalid_json_raises_invalid_response_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>bad gateway</html>")

    with _make_client(handler) as client, pytest.raises(TmsInvalidResponseError):
        client.get_shipment("DLV001")


def test_register_webhook_and_create_sandbox_ndr() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/webhooks":
            return httpx.Response(201, json={"id": "wh1", "url": "https://example.test/hook"})
        if request.url.path == "/v1/sandbox/ndr":
            return httpx.Response(201, json=_sample_ndr("NDR_NEW", "AWB_NEW"))
        raise AssertionError(request.url)

    with _make_client(handler) as client:
        wh = client.register_webhook("https://example.test/hook")
        ndr = client.create_sandbox_ndr("ADDRESS_ISSUE", language="hinglish", customer_name="Test")
    assert wh["id"] == "wh1"
    assert ndr.awb == "AWB_NEW"
