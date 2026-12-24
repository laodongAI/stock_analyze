"""Canonical adapter facade tests using deterministic provider fixtures."""
from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from infrastructure.market_data.canonical import (
    CanonicalMarketDataProvider,
    market_bars_from_frame,
    quote_snapshot_from_mapping,
)


def test_market_bars_use_only_normalized_lot_volume_and_preserve_unknown_provenance():
    frame = pd.DataFrame({
        "datetime": [pd.Timestamp("2026-12-18 09:35")],
        "open": [100], "high": [102], "low": [99], "close": [101],
        "volume": [12], "amount": [1212],
    })
    bars = market_bars_from_frame("sina", "sz123001", "bond", frame, 5)
    assert len(bars) == 1
    bar = bars[0]
    assert bar.volume == 12
    assert bar.volume_unit == "lot"
    assert bar.amount == 1212
    assert bar.amount_unit == "CNY"
    assert bar.completed is None
    assert bar.quality.status == "unknown"
    assert set(bar.quality.missing_fields) == {"source_timestamp", "completed"}
    assert "bar_completion_not_provided" in bar.quality.warnings
    assert bar.source_timestamp is None
    assert bar.ingested_at is None
    assert bar.conversion_version == "provider-window-lot-v1"


def test_daily_bar_uses_date_column_and_has_no_minute_interval():
    frame = pd.DataFrame({
        "date": [pd.Timestamp("2026-12-18")],
        "open": [100], "high": [102], "low": [99], "close": [101],
        "volume": [12],
    })
    bar = market_bars_from_frame("tencent", "sz123001", "bond", frame, None)[0]
    assert bar.interval_min is None
    assert bar.timestamp == datetime(2026, 12, 18)


def test_canonical_provider_facade_calls_normalized_provider_methods_only():
    frame = pd.DataFrame({
        "datetime": [pd.Timestamp("2026-12-18 09:35")],
        "open": [100], "high": [102], "low": [99], "close": [101],
        "volume": [12],
    })
    legacy = SimpleNamespace(
        minute_window=lambda *args: frame,
        daily=lambda *args: frame.rename(columns={"datetime": "date"}),
        quotes=lambda *args: {"sz123001": {"price": 123.4}},
    )
    adapter = CanonicalMarketDataProvider("tencent", legacy)
    assert adapter.minute_bars("bond", "sz123001", 5, "20261218")[0].volume_unit == "lot"
    assert adapter.daily_bars("sz123001", "bond")[0].interval_min is None
    quote = adapter.quote_snapshot("bond", "sz123001")
    assert quote.timestamp is None
    assert quote.price == 123.4
    assert quote.volume is None


def test_quote_conversion_does_not_guess_timestamp_or_volume_unit():
    quote = quote_snapshot_from_mapping(
        "sina", "sh113000", "bond", {"price": 100.2, "volume": 120},
    )
    assert quote.timestamp is None
    assert quote.volume is None
    assert "source_timestamp" in quote.quality.missing_fields


def test_market_bar_converter_rejects_raw_kline_frame_without_timestamp_column():
    frame = pd.DataFrame({"open": [1], "high": [2], "low": [1], "close": [2], "volume": [1]})
    with pytest.raises(ValueError, match="missing columns"):
        market_bars_from_frame("sina", "sh113000", "bond", frame, 5)
