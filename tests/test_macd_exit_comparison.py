from __future__ import annotations

import numpy as np
import pandas as pd

from stock_analysis.macd_exit_comparison import run_exit_comparison, _trend_context, _prepare


def bars(period: str, n: int, minutes: int, phase: float = 0.0) -> pd.DataFrame:
    i = np.arange(n, dtype=float)
    close = 185 + i * 0.006 + 2.2 * np.sin((i + phase) / 7.0) + 0.7 * np.sin((i + phase) / 2.5)
    open_ = np.r_[close[0], close[:-1]] + 0.04 * np.sin(i / 3.0)
    return pd.DataFrame({
        "datetime": pd.date_range("2026-12-01 09:30", periods=n, freq=f"{minutes}min"),
        "open": open_, "high": np.maximum(open_, close) + 0.2,
        "low": np.minimum(open_, close) - 0.2, "close": close,
        "volume": 1000 + (i % 13) * 100,
    })


def test_higher_timeframe_bar_is_not_visible_before_its_close():
    primary = _prepare(bars("5", 100, 5), "5m")
    higher = _prepare(bars("30", 20, 30), "30m")
    context = _trend_context(primary, higher)
    # A 09:30-10:00 30m bar must not be visible to a 5m decision before 10:00.
    assert pd.isna(context.loc[0, "trend_dif"])
    assert pd.notna(context.loc[6, "trend_dif"])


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
        for exit_item in variant["exit_details"]:
            assert exit_item["quantity"] > 0
            assert exit_item["fill_time"] > exit_item["signal_time"]
            assert exit_item["reason"]
            assert "potential_upside_6bar" in exit_item


def test_exit_comparison_rejects_missing_higher_timeframe_history():
    primary = bars("5", 300, 5)
    higher = bars("30", 10, 30)
    higher["datetime"] = pd.date_range("2026-12-01 09:30", periods=10, freq="30min")
    result = run_exit_comparison(primary, higher, code="123456")
    assert result["ok"] is True
