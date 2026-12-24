import time

from application.services.market_data_health import MarketDataHealthRegistry


def test_health_registry_starts_unknown_and_blocks_entry():
    registry = MarketDataHealthRegistry()
    snapshot = registry.snapshot()

    assert snapshot["overall_status"] == "UNKNOWN"
    assert snapshot["risk_impact"]["entry_blocked"] is True
    assert {row["component_id"]: row["status"] for row in snapshot["components"]}[
        "index_399006_15m"
    ] == "UNKNOWN"


def test_fallback_success_is_degraded_and_has_correlated_diagnostic():
    registry = MarketDataHealthRegistry()
    correlation_id = "request-123"

    registry.record_attempt(
        "index_399006_15m", provider_id="sina_kline", success=True,
        started_at=time.monotonic(), fallback_used=True,
        quality_status="unknown", correlation_id=correlation_id,
    )
    result = registry.diagnostics("index_399006_15m")

    assert result["current"]["status"] == "DEGRADED"
    assert result["current"]["active_source"] == "sina_kline"
    assert result["items"][0]["correlation_id"] == correlation_id
    assert result["items"][0]["fallback_used"] is True


def test_provider_failure_is_failed_and_error_is_sanitized():
    registry = MarketDataHealthRegistry()

    registry.record_attempt(
        "index_399006_daily", provider_id="eastmoney", success=False,
        started_at=time.monotonic(),
        error=RuntimeError("account=123456789 password=hunter2"),
    )
    result = registry.diagnostics("index_399006_daily")

    assert result["current"]["status"] == "FAILED"
    assert result["current"]["consecutive_failures"] == 1
    message = result["items"][0]["sanitized_message"]
    assert "123456789" not in message
    assert "hunter2" not in message


def test_diagnostics_are_bounded_and_paginated():
    registry = MarketDataHealthRegistry(event_limit=100)
    for index in range(5):
        registry.record_attempt(
            "index_399006_15m", provider_id="eastmoney", success=False,
            started_at=time.monotonic(), error=f"failure-{index}",
        )

    first = registry.diagnostics("index_399006_15m", limit=2, offset=0)
    second = registry.diagnostics("index_399006_15m", limit=2, offset=2)

    assert first["total"] == 5
    assert len(first["items"]) == 2
    assert len(second["items"]) == 2
    assert first["items"][0]["event_id"] != second["items"][0]["event_id"]
