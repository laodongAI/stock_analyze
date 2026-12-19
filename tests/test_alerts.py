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

    rebound = next(item for item in found if item[2] == "15分钟反弹过前开")
    assert len(rebound) == 6
    snapshot = rebound[5]
    assert snapshot["snapshot_type"] == "alert_input_context"
    assert snapshot["replay_capability"] == "context_only"
    assert len(snapshot["source_frames"]["bond_15m"]) == len(df)
    assert snapshot["source_frames"]["bond_15m"][-1]["close"] == pytest.approx(100.6)


def test_clear_alerts_for_closed_positions_only_touches_stoploss():
    """平仓清理（2026-12-01 用户报告）：已卖出的券止损预警三层移除，其余不误删。"""
    from stock_analysis import alerts
    engine = alerts.AlertEngine()
    # 两只券的止损 + 一只券的非止损预警
    engine.push("118062", "天准转债", "止损提醒", "亏-6.44%", "2026-12-01")
    engine.push("127053", "豪美转债", "止损提醒", "亏-18.27%", "2026-12-01")
    engine.push("118062", "天准转债", "放量突破", "突破信号", "2026-12-01")
    # 实际只持有 127053 → 118062 的止损应被清掉，非止损类保留
    removed = engine.clear_alerts_for_closed_positions({"127053"})
    assert removed == 1
    kinds = {(r["code"], r["kind"]) for r in engine.alerts}
    assert ("118062", "止损提醒") not in kinds
    assert ("127053", "止损提醒") in kinds
    assert ("118062", "放量突破") in kinds          # 与持仓无关的预警绝不误删
    conn = engine._persist_db()
    assert conn.execute("SELECT COUNT(*) FROM recent_alert WHERE code='118062' "
                        "AND kind LIKE '%止损%'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM recent_alert WHERE code='118062' "
                        "AND kind='放量突破'").fetchone()[0] == 1
    # 去重表同步清理：日后重新买入可再次提醒
    assert not any(k[0] == "118062" and "止损" in k[1] for k in engine._seen)


def test_live_held_codes_freshness_gate():
    """em_sync.live_held_codes：新鲜返回在持集合；过旧/无数据返回 None（绝不误判清仓）。"""
    from datetime import datetime, timedelta
    from stock_analysis import em_sync
    em_sync.reset_incremental()
    conn = em_sync._conn()
    with conn:
        conn.execute("DELETE FROM em_position")
        assert em_sync.live_held_codes() is None          # 空表=从未同步
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        old = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("INSERT OR REPLACE INTO em_position(code,name,num,updated_at)"
                     " VALUES ('127053','豪美转债',60,?)", (now,))
        conn.execute("INSERT OR REPLACE INTO em_position(code,name,num,updated_at)"
                     " VALUES ('118062','天准转债',0,?)", (now,))
        assert em_sync.live_held_codes() == {"127053"}    # num=0 不算在持
        conn.execute("UPDATE em_position SET updated_at=?", (old,))
        assert em_sync.live_held_codes() is None          # 过旧=不可判定
        with conn:
            conn.execute("DELETE FROM em_position")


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
