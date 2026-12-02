import pandas as pd
import pytest

from stock_analysis.paper_bar_adapter import resample_completed_bars


def _bars(count=31):
    stamps = pd.date_range("2026-12-03 09:30", periods=count, freq="min")
    return pd.DataFrame({
        "datetime": stamps, "open": range(100, 100 + count),
        "high": range(101, 101 + count), "low": range(99, 99 + count),
        "close": range(100, 100 + count), "volume": [10] * count,
    })


def test_resample_only_emits_full_completed_windows():
    bars = _bars(31)
    result = resample_completed_bars(bars, 5, now=pd.Timestamp("2026-12-03 10:01"))
    assert len(result) == 6
    assert result.iloc[0]["datetime"] == pd.Timestamp("2026-12-03 09:30")
    assert result.iloc[-1]["datetime"] == pd.Timestamp("2026-12-03 09:55")


def test_resample_15m_does_not_use_partial_bar():
    result = resample_completed_bars(_bars(29), 15, now=pd.Timestamp("2026-12-03 10:00"))
    assert len(result) == 1


def test_resample_rejects_unsupported_period():
    with pytest.raises(ValueError):
        resample_completed_bars(_bars(), 1)


def test_resample_missing_data_returns_empty():
    assert resample_completed_bars(None, 5).empty
