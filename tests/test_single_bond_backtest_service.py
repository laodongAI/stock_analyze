from types import SimpleNamespace
import logging

import pandas as pd
import pytest

from application.services.single_bond_backtest import (
    SingleBondBacktestError, SingleBondBacktestService,
)


def _bars():
    stamps = pd.date_range("2026-11-16 09:30", periods=65, freq="5min")
    close = pd.Series([100 + i * 0.1 for i in range(65)])
    return pd.DataFrame({
        "datetime": stamps, "date": stamps.normalize(),
        "open": close, "high": close + 0.2, "low": close - 0.2,
        "close": close, "volume": [1000] * 65,
    })


def _service(frame=None, *, recorded=None):
    bars = frame if frame is not None else _bars()
    params = SimpleNamespace(stop_loss=0.02, take_profit=0.0, vol_mult=1.5, breakout_window=20)
    index = pd.RangeIndex(len(bars))
    return SingleBondBacktestService(
        validate_code=lambda code: None if code == "123456" else "代码必须是6位数字",
        supported_periods=("daily", "5", "15"),
        daily_params=params, minute_params=params, bars_per_year={"5": 4800, "15": 1600},
        cost=0.001, fetch_bond_daily=lambda code: bars,
        fetch_bond_kline=lambda code, period: bars,
        fetch_index_kline=lambda code, period: bars,
        fetch_index_daily=lambda code: bars,
        build_signals=lambda df, *args, **kwargs: pd.DataFrame({"entry": [False] * len(df), "turn_up": [False] * len(df)}),
        run_backtest=lambda *args, **kwargs: SimpleNamespace(
            metrics={"total_return": 0.01},
            equity=pd.Series([100000.0, 101000.0], index=index[:2]),
            trades=pd.DataFrame([{
                "entry_time": pd.Timestamp("2026-11-16 09:35"),
                "exit_time": pd.Timestamp("2026-11-16 09:40"),
                "entry_price": 100.5, "exit_price": 101.0, "ret": 0.005,
            }]),
        ),
        indicator_macd=lambda close: pd.DataFrame({"dif": [0.1] * len(close), "dea": [0.05] * len(close), "hist": [0.05] * len(close)}),
        indicator_kdj=lambda df: pd.DataFrame({"k": [50] * len(df), "d": [45] * len(df), "j": [60] * len(df)}),
        indicator_rsi=lambda close, period: pd.Series([55.0] * len(close)),
        signal_params=lambda period: SimpleNamespace(rsi_period=14),
        record_history=lambda *args, **kwargs: recorded.append((args, kwargs)) if recorded is not None else None,
        logger=logging.getLogger("single-bond-backtest-test"),
    )


def test_single_bond_backtest_preserves_chart_and_trade_response():
    recorded = []
    result = _service(recorded=recorded).run({"code": "123456", "period": "5", "entry_mode": "turn"})
    assert result["bars"] == 65
    assert result["metrics"]["total_return"] == 0.01
    assert len(result["kline"]["times"]) == 65
    assert result["trade_marks"] == [
        {"i": 1, "kind": "buy", "price": 100.5, "ret": 0.005},
        {"i": 2, "kind": "sell", "price": 101.0, "ret": 0.005},
    ]
    assert result["indicators"]["rsi"][0] == 55.0
    assert recorded[0][0][:3] == ("single", "123456", "5")


def test_single_bond_backtest_validates_code_period_and_data():
    with pytest.raises(SingleBondBacktestError, match="6位数字"):
        _service().run({"code": "bad"})
    with pytest.raises(SingleBondBacktestError, match="不支持的周期"):
        _service().run({"code": "123456", "period": "2"})
    with pytest.raises(SingleBondBacktestError, match="数据不足"):
        _service(pd.DataFrame()).run({"code": "123456", "period": "5"})


def test_single_bond_backtest_normalizes_legacy_percent_stop_loss():
    captured = {}
    service = _service()
    original = service.run_backtest
    def capture(signals, code, params, **kwargs):
        captured["stop_loss"] = params.stop_loss
        return original(signals, code, params, **kwargs)
    service.run_backtest = capture
    service.run({"code": "123456", "period": "5", "stop_loss": 2})
    assert captured["stop_loss"] == pytest.approx(0.02)
