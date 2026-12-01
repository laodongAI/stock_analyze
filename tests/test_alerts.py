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


def test_alert_retention_config_roundtrip_and_validation():
    """预警保留时长可配置：档位校验、落库读回、非法值拒绝（复原默认）。"""
    import pytest
    from stock_analysis import alerts
    original = alerts.get_alert_retention_hours()
    try:
        r = alerts.set_alert_retention_hours(6)          # 不传引擎：只存配置不清理
        assert r["ok"] is True and r["removed"] == 0
        assert alerts.get_alert_retention_hours() == 6
        with pytest.raises(ValueError):
            alerts.set_alert_retention_hours(7)          # 非白名单档位拒绝
    finally:
        back = original if original in alerts.ALERT_RETENTION_CHOICES else 24
        alerts.set_alert_retention_hours(back)


def test_prune_old_alerts_removes_expired_rows_and_memory():
    """需求2（2026-12-01）：超过保留时长的历史预警被定时清理（SQLite+内存）。"""
    from stock_analysis import alerts
    engine = alerts.AlertEngine()
    conn = engine._persist_db()
    old_ts = "2020-01-01 09:00:00"        # 远超 ALERT_RETENTION_HOURS 的时龄
    fresh_ts = "2099-01-01 09:00:00"      # 未来时间：永不过期，验证不误删
    with conn:
        conn.execute("INSERT INTO recent_alert(pushed_at,code,name,kind,detail,dedup_extra)"
                     " VALUES (?,?,?,?,?,?)", (old_ts, "113000", "旧券", "止损", "旧", ""))
        conn.execute("INSERT INTO recent_alert(pushed_at,code,name,kind,detail,dedup_extra)"
                     " VALUES (?,?,?,?,?,?)", (fresh_ts, "113001", "新券", "止损", "新", ""))
    engine.alerts.appendleft({"time": "09:00:00", "ts": old_ts, "code": "113000",
                              "name": "旧券", "kind": "止损", "detail": "旧"})
    removed = engine._prune_old_alerts()
    assert removed >= 1
    assert conn.execute("SELECT COUNT(*) FROM recent_alert WHERE pushed_at=?",
                        (old_ts,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM recent_alert WHERE pushed_at=?",
                        (fresh_ts,)).fetchone()[0] == 1   # 未超龄的不动
    assert all(str(a.get("ts") or "") >= "2021" for a in engine.alerts)  # 内存同步清掉
