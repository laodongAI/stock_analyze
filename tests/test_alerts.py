import pandas as pd
import pytest

from stock_analysis.alerts import rebound_above_previous_open


def _bars(previous_open: float, current_close: float) -> pd.DataFrame:
    return pd.DataFrame({
        "datetime": pd.to_datetime(["2026-11-25 09:45", "2026-11-25 10:00"]),
        "open": [previous_open, previous_open],
        "close": [previous_open - 0.5, current_close],
    })


def test_rebound_alert_when_current_close_exceeds_previous_open():
    result = rebound_above_previous_open(_bars(100.0, 100.6))

    assert result is not None
    kind, detail, dedup_extra = result
    assert kind == "15分钟反弹过前开"
    assert "100.600" in detail
    assert "100.000" in detail
    assert "+0.60%" in detail
    assert dedup_extra == "2026-11-25 09:45"


@pytest.mark.parametrize("current_close", [99.9, 100.0])
def test_rebound_alert_requires_close_strictly_above_previous_open(current_close):
    assert rebound_above_previous_open(_bars(100.0, current_close)) is None


def test_rebound_alert_requires_two_bars_and_positive_previous_open():
    assert rebound_above_previous_open(_bars(100.0, 101.0).iloc[:1]) is None
    assert rebound_above_previous_open(_bars(0.0, 1.0)) is None


def test_scan_bond_includes_rebound_alert_during_trading(monkeypatch):
    from stock_analysis import alerts, bonds

    df = _bars(100.0, 100.6)
    df["date"] = pd.Timestamp("2026-11-25").date()
    df["low"] = 99.0
    df["high"] = 100.5
    df["volume"] = 100.0
    monkeypatch.setattr(alerts, "is_trading_time", lambda: True)
    monkeypatch.setattr(alerts, "fetch_bond_kline", lambda code, period: df)
    monkeypatch.setattr(alerts, "fetch_bond_minute", lambda code, period: df)
    monkeypatch.setattr(alerts, "boundary_flip", lambda *args: None)
    monkeypatch.setattr(bonds, "fetch_bond_daily", lambda code: df.iloc[:0])

    engine = alerts.AlertEngine()
    row = {"code": "123456", "name": "测试转债", "trade": 100.6, "changepercent": 1.0}

    found = engine._scan_bond(row, {}, (None, None))

    assert any(item[2] == "15分钟反弹过前开" for item in found)
