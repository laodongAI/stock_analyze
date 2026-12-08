from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from stock_analysis.macd_crossover_backtest import run_macd_crossover, run_variant, VARIANTS


def make_bars(n: int = 240) -> pd.DataFrame:
    i = np.arange(n, dtype=float)
    close = 100 + i * 0.012 + 1.8 * np.sin(i / 8.0) + 0.55 * np.sin(i / 2.7)
    open_ = np.r_[close[0], close[:-1]] + 0.03 * np.sin(i / 3.0)
    return pd.DataFrame({
        "datetime": pd.date_range("2026-12-01 09:35", periods=n, freq="5min"),
        "open": open_, "high": np.maximum(open_, close) + 0.15,
        "low": np.minimum(open_, close) - 0.15, "close": close,
        "volume": 1000 + (i % 17) * 90,
    })


def test_macd_crossover_reports_three_variants_and_next_bar_execution():
    frame = make_bars()
    result = run_macd_crossover(frame, code="123456", name="测试转债")

    assert result["ok"] is True
    assert result["bars"] == len(frame)
    assert [item["variant"] for item in result["results"]] == ["pure", "volume", "trend"]
    assert result["execution"]["signal"] == "bar_close"
    assert result["execution"]["fill"] == "next_bar_open"
    for variant in result["results"]:
        for trade in variant["trades_detail"]:
            entry_signal = pd.Timestamp(trade["entry_signal_time"])
            entry_time = pd.Timestamp(trade["entry_time"])
            assert entry_time > entry_signal
            exit_signal = pd.Timestamp(trade["exit_signal_time"])
            exit_time = pd.Timestamp(trade["exit_time"])
            assert exit_time > exit_signal
            assert trade["quantity"] % 10 == 0
        assert np.isfinite(variant["total_return"])
        assert np.isfinite(variant["max_drawdown"])


def test_macd_crossover_rejects_invalid_parameters_and_short_history():
    frame = make_bars(30)
    with pytest.raises(ValueError, match="有效K线不足"):
        run_variant(frame, variant=VARIANTS[0])
    with pytest.raises(ValueError, match="MACD参数"):
        run_macd_crossover(make_bars(), code="123456", fast=26, slow=12)


def test_macd_crossover_keeps_open_position_as_unrealized_not_fake_fill():
    frame = make_bars()
    result = run_macd_crossover(frame, code="123456")
    for variant in result["results"]:
        position = variant["open_position"]
        if position["quantity"]:
            assert variant["unrealized_pnl"] != 0 or position["entry_time"] is not None
            assert all(t["exit_time"] <= result["data_end"] for t in variant["trades_detail"])
