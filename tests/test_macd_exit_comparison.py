from __future__ import annotations

import numpy as np
import pandas as pd

from stock_analysis.macd_exit_comparison import run_exit_comparison, _trend_context, _prepare, _complete_higher_bars


def bars(period: str, n: int, minutes: int, phase: float = 0.0) -> pd.DataFrame:
    i = np.arange(n, dtype=float)
    close = 185 + i * 0.006 + 2.2 * np.sin((i + phase) / 7.0) + 0.7 * np.sin((i + phase) / 2.5)
    open_ = np.r_[close[0], close[:-1]] + 0.04 * np.sin(i / 3.0)
    return pd.DataFrame({
        "datetime": pd.date_range("2026-12-01 09:35" if minutes == 5 else "2026-12-01 10:00", periods=n, freq=f"{minutes}min"),
        "open": open_, "high": np.maximum(open_, close) + 0.2,
        "low": np.minimum(open_, close) - 0.2, "close": close,
        "volume": 1000 + (i % 13) * 100,
    })


def test_higher_timeframe_bar_is_not_visible_before_its_close():
    primary = _prepare(bars("5", 100, 5), "5m")
    higher = _prepare(bars("30", 20, 30), "30m")
    context = _trend_context(primary, higher)
    # 30m bar ending at 10:00 is unavailable to 09:35 decision, available at 10:00.
    assert pd.isna(context.loc[0, "trend_dif"])
    assert pd.notna(context.loc[5, "trend_dif"])


def test_exit_comparison_returns_four_variants_and_sell_fly_attribution():
    primary = bars("5", 600, 5)
    higher = bars("30", 100, 30, phase=2.0)
    result = run_exit_comparison(primary, higher, code="123456", initial_cash=100000)
    assert result["ok"] is True
    assert result["period"] == "5"
    assert result["higher_period"] == "30"
    assert [x["variant"] for x in result["results"]] == [
        "pure", "partial", "trend", "combined"
    ]
    for variant in result["results"]:
        assert np.isfinite(variant["total_return"])
        assert np.isfinite(variant["max_drawdown"])
        assert set(variant["potential_drawdown_after_exit"]) == {"3", "6", "12"}
        for exit_item in variant["exit_details"]:
            assert exit_item["quantity"] > 0
            assert exit_item["fill_time"] > exit_item["signal_time"]
            assert exit_item["reason"]
            assert "potential_upside_6bar" in exit_item
            assert "potential_drawdown_6bar" in exit_item
            assert exit_item["potential_drawdown_6bar"] is None or exit_item["potential_drawdown_6bar"] >= 0


def test_exit_comparison_rejects_missing_higher_timeframe_history():
    import pytest
    primary = bars("5", 300, 5)
    higher = bars("30", 10, 30)
    with pytest.raises(ValueError, match="至少需要40根Bar"):
        run_exit_comparison(primary, higher, code="123456")



def test_incomplete_30m_bucket_is_excluded():
    primary = pd.DataFrame({
        "datetime": list(pd.date_range("2026-12-01 09:35", periods=6, freq="5min"))
        + list(pd.date_range("2026-12-01 10:05", periods=5, freq="5min"))
    })
    higher = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-01 10:00", "2026-12-01 10:30"]),
        "open": [100, 101], "high": [101, 102], "low": [99, 100],
        "close": [100.5, 101.5], "volume": [6000, 5000],
    })
    complete = _complete_higher_bars(primary, higher)
    assert complete["datetime"].tolist() == [pd.Timestamp("2026-12-01 10:00")]
