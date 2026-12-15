from types import SimpleNamespace
import logging
import re

import pandas as pd
import pytest

from application.services.portfolio_backtest import (
    PortfolioBacktestError, PortfolioBacktestService,
)


def _frame():
    dates = pd.date_range("2026-01-01", periods=65, freq="D")
    close = pd.Series([100 + i * 0.1 for i in range(65)])
    return pd.DataFrame({
        "date": dates, "open": close, "high": close + 0.2,
        "low": close - 0.2, "close": close, "volume": [1000] * 65,
    })


class _Universe:
    def get_pool(self, pool_id, as_of=None):
        return None

    def list_pool_snapshots(self, *args):
        return []

    def trading_dates(self, *args):
        return []

    def last_trading_day(self):
        return pd.Timestamp("2026-12-14").date()


def _service(*, bars=None, universe=None, captured=None):
    params = SimpleNamespace(stop_loss=0.02, take_profit=0.0, vol_mult=1.5, breakout_window=20)
    def run_portfolio(frames, *args, **kwargs):
        if captured is not None:
            captured["codes"] = set(frames)
            captured["kwargs"] = kwargs
        return {"trades": [{"entry_time": pd.Timestamp("2026-01-02"),
                            "exit_time": pd.Timestamp("2026-01-03")}],
                "metrics": {"total_return": 0.02}}
    return PortfolioBacktestService(
        supported_periods=("daily", "weekly", "5"),
        code_pattern=re.compile(r"^\\d{6}$"),
        daily_params=params, minute_params=params, bars_per_year={"5": 4800},
        fetch_bond_bars=lambda code, period: (bars or {}).get(code, _frame()),
        fetch_index_daily=lambda code: _frame(),
        fetch_index_kline=lambda code, period: _frame(),
        run_portfolio=run_portfolio, universe_queries=universe or _Universe(),
        logger=logging.getLogger("portfolio-backtest-test"),
    )


def test_portfolio_backtest_loads_bounded_universe_and_preserves_result_shape():
    captured = {}
    result = _service(captured=captured).run({
        "codes": ["123456", "654321", "123456"], "period": "daily",
        "cash": 100000, "max_positions": 3,
    })
    assert captured["codes"] == {"123456", "654321"}
    assert result["requested_codes"] == 2
    assert result["loaded_codes"] == 2
    assert result["total_bars"] == 130
    assert result["trades"][0]["entry_time"] == "2026-01-02 00:00:00"


def test_portfolio_backtest_rejects_bad_codes_and_unsupported_period():
    with pytest.raises(PortfolioBacktestError, match="代码必须是6位数字"):
        _service().run({"codes": ["bad", "654321"], "period": "daily"})
    with pytest.raises(PortfolioBacktestError, match="不支持的周期"):
        _service().run({"codes": ["123456", "654321"], "period": "2"})


def test_dynamic_pool_requires_every_daily_snapshot():
    class DynamicUniverse(_Universe):
        def get_pool(self, pool_id, as_of=None):
            return {"pool_type": "dynamic"}
        def list_pool_snapshots(self, *args):
            return [{"snapshot_date": "2026-01-05", "codes": ["123456", "654321"]}]
        def trading_dates(self, *args):
            return ["2026-01-05", "2026-01-06"]
    with pytest.raises(PortfolioBacktestError, match="缺少 1 个交易日收盘快照"):
        _service(universe=DynamicUniverse()).run({
            "codes": [], "pool_id": "pool-1", "period": "daily",
            "start_date": "2026-01-05", "end_date": "2026-01-06",
        })
