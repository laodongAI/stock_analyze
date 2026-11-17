"""后端性能采样器单测。"""
import pytest

from stock_analysis.performance import (
    performance_snapshot,
    record_timing,
    record_gauge,
    reset_performance_metrics,
    timed,
)


@pytest.fixture(autouse=True)
def _reset_metrics():
    reset_performance_metrics()
    yield
    reset_performance_metrics()


def test_timed_records_success_and_exception():
    @timed("test.operation")
    def succeed():
        return 42

    @timed("test.failure")
    def fail():
        raise RuntimeError("expected")

    assert succeed() == 42
    with pytest.raises(RuntimeError):
        fail()

    metrics = {item["name"]: item for item in performance_snapshot()["metrics"]}
    assert metrics["test.operation"]["count"] == 1
    assert metrics["test.operation"]["errors"] == 0
    assert metrics["test.operation"]["last_ms"] >= 0
    assert metrics["test.failure"]["count"] == 1
    assert metrics["test.failure"]["errors"] == 1


def test_metric_samples_are_bounded_but_total_count_is_preserved():
    for value in range(600):
        record_timing("test.repeated", value)

    metric = performance_snapshot()["metrics"][0]
    assert metric["count"] == 600
    assert metric["sample_count"] == 512
    assert metric["last_ms"] == 599
    assert metric["max_ms"] == 599


def test_metric_names_are_low_cardinality_safe_and_sorted_by_p95():
    record_timing("slow", 100)
    record_timing("fast", 2)

    rows = performance_snapshot()["metrics"]
    assert rows[0]["name"] == "slow"
    assert rows[1]["name"] == "fast"



def test_gauge_metrics_are_reported_separately_from_timings():
    record_timing("api.test", 12)
    record_gauge("browser.heap_used_mb", 256.5)
    snapshot = performance_snapshot()

    assert snapshot["metrics"][0]["name"] == "api.test"
    assert snapshot["gauges"][0]["name"] == "browser.heap_used_mb"
    assert snapshot["gauges"][0]["last_value"] == 256.5
