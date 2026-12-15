from types import SimpleNamespace

import pandas as pd
import pytest

from application.services.daytrade_backtest import (
    DaytradeBacktestError, DaytradeBacktestService,
)


def _bars():
    stamps = pd.date_range("2026-11-16 09:30", periods=25, freq="min")
    close = [100 + index * 0.1 for index in range(25)]
    return pd.DataFrame({
        "datetime": stamps, "date": stamps.normalize(),
        "open": close, "high": [value + 0.2 for value in close],
        "low": [value - 0.2 for value in close], "close": close,
        "volume": [1000] * 25,
    })


def _service(frame=None):
    def run_backtest(*args, **kwargs):
        return SimpleNamespace(
            trades=pd.DataFrame([{"entry_time": pd.Timestamp("2026-11-16 09:35"),
                                  "exit_time": pd.Timestamp("2026-11-16 09:40"),
                                  "ret": 0.01}]),
            equity=pd.Series([100000.0, 100100.0],
                             index=pd.date_range("2026-11-16 09:30", periods=2, freq="5min")),
            metrics={"total_return": 0.001},
        )
    return DaytradeBacktestService(
        validate_code=lambda code: None if code == "123456" else "invalid code",
        best_variant=lambda: {"variant": "auto", "days": 20, "avg_ret": 0.01, "win_rate": 0.6},
        variant_kwargs=lambda variant: {"variant": variant},
        fetch_bond_minute=lambda code, period: frame if frame is not None else _bars(),
        fetch_index_minute=lambda code, period: _bars(),
        bond_stock_mapping=lambda code: {"stock_code": "000001"},
        fetch_stock_kline=lambda code, period: _bars(),
        run_backtest=run_backtest, bond_cost=0.001,
        timestamp=lambda value: pd.Timestamp(value).normalize(),
        is_na=pd.isna, logger=__import__("logging").getLogger("daytrade-test"),
    )


def test_daytrade_backtest_returns_legacy_response_shape():
    result = _service().run({"code": "123456", "period": "1", "cash": 100000})
    assert result["ok"] is True
    assert result["bars"] == 25
    assert result["auto_strategy"]["variant"] == "auto"
    assert result["trades"][0]["entry_time"] == "2026-11-16 09:35:00"
    assert {"ma5", "ma10", "ma20", "dif", "dea", "hist", "kdj_k", "rsi"} <= set(result["indicators"])


def test_daytrade_backtest_rejects_invalid_code_and_empty_data():
    with pytest.raises(DaytradeBacktestError):
        _service().run({"code": "bad"})
    with pytest.raises(DaytradeBacktestError) as error:
        _service(pd.DataFrame()).run({"code": "123456"})
    assert error.value.status_code == 404
