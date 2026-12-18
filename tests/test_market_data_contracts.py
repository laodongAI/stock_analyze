"""Validation tests for canonical market-data contracts."""
from datetime import datetime

import pytest

from infrastructure.market_data.contracts import DataQuality, MarketBar, QuoteSnapshot


def test_market_bar_preserves_unknown_completion_and_provenance():
    bar = MarketBar(
        provider_id="eastmoney", symbol="sh113000", asset="bond",
        timestamp=datetime(2026, 12, 18, 9, 35), interval_min=5,
        open=100, high=102, low=99, close=101, volume=120,
        volume_unit="lot",
    )
    assert bar.completed is None
    assert bar.source_timestamp is None
    assert bar.ingested_at is None
    assert bar.amount is None
    assert bar.timestamp_timezone == "Asia/Shanghai"


def test_market_bar_accepts_daily_interval_and_explicit_amount():
    bar = MarketBar(
        provider_id="sina", symbol="sh113000", asset="bond",
        timestamp=datetime(2026, 12, 18), interval_min=None,
        open=100, high=102, low=99, close=101, volume=120,
        volume_unit="lot", amount=120000, amount_unit="CNY",
        conversion_version="bond-volume-v1",
    )
    assert bar.interval_min is None
    assert bar.amount_unit == "CNY"


@pytest.mark.parametrize(
    "kwargs",
    (
        {"volume": -1},
        {"high": 98},
        {"low": 102},
        {"amount": -10},
    ),
)
def test_market_bar_rejects_invalid_numeric_contract(kwargs):
    values = dict(
        provider_id="eastmoney", symbol="sh113000", asset="bond",
        timestamp=datetime(2026, 12, 18, 9, 35), interval_min=5,
        open=100, high=102, low=99, close=101, volume=120,
        volume_unit="lot",
    )
    values.update(kwargs)
    with pytest.raises(ValueError):
        MarketBar(**values)


def test_quote_snapshot_allows_missing_source_time_but_requires_units_for_values():
    quote = QuoteSnapshot(
        provider_id="tencent", symbol="sz123001", asset="bond",
        timestamp=datetime(2026, 12, 18, 9, 35), price=123.4,
        volume=10, volume_unit="lot",
    )
    assert quote.source_timestamp is None
    assert quote.quality.status == "unknown"
    with pytest.raises(ValueError, match="volume_unit"):
        QuoteSnapshot(
            provider_id="tencent", symbol="sz123001", asset="bond",
            timestamp=datetime(2026, 12, 18, 9, 35), price=123.4, volume=10,
        )


def test_data_quality_rejects_invalid_latency_and_status():
    with pytest.raises(ValueError):
        DataQuality(status="good")
    with pytest.raises(ValueError):
        DataQuality(source_latency_ms=-1)
