# -*- coding: utf-8 -*-
"""开盘强势扫描：因果边界、缺失数据和评分测试。"""
import pandas as pd

from stock_analysis.strength_scan import score_bond_features


def _bars(days=4):
    frames = []
    dates = pd.bdate_range("2026-11-23", periods=days)
    for day_i, day in enumerate(dates):
        stamp = pd.Timestamp(day).replace(hour=9, minute=45)
        base = 100 + day_i * 0.5
        frames.append({
            "datetime": stamp, "open": base, "high": base + 0.8,
            "low": base - 0.2, "close": base + 0.5,
            "volume": 1000 + day_i * 100,
        })
        for slot in range(1, 15):
            ts = stamp + pd.Timedelta(minutes=15 * slot)
            px = base + 0.5 + slot * 0.02
            frames.append({
                "datetime": ts, "open": px - 0.02, "high": px + 0.1,
                "low": px - 0.1, "close": px, "volume": 800 + slot,
            })
    return pd.DataFrame(frames)


def test_opening_score_uses_only_first_completed_bar_of_target_day():
    bars = _bars()
    target = bars["datetime"].dt.date.max()
    baseline = score_bond_features(bars, as_of=target)
    # 修改目标日 10:00 之后的极端行情，不应改变开盘评分和信号时间。
    changed = bars.copy()
    later = changed["datetime"].dt.date == target
    later &= changed["datetime"].dt.time > pd.Timestamp("09:45").time()
    changed.loc[later, ["open", "high", "low", "close", "volume"]] = [1, 999, 0.1, 900, 999999]
    altered = score_bond_features(changed, as_of=target)
    assert altered["opening_return_pct"] == baseline["opening_return_pct"]
    assert altered["opening_volume_ratio"] == baseline["opening_volume_ratio"]
    assert altered["signal_time"] == baseline["signal_time"]
    assert altered["macd_zone"] == baseline["macd_zone"]
    assert altered["macd_hist"] == baseline["macd_hist"]


def test_opening_scan_requires_0945_bar():
    bars = _bars()
    target = bars["datetime"].dt.date.max()
    bars = bars[bars["datetime"].dt.date < target]
    result = score_bond_features(bars, as_of=target)
    assert result["eligible"] is False
    assert "09:45" in result["reason"]


def test_missing_factors_are_penalized_not_filled_with_neutral_values():
    bars = _bars()
    target = bars["datetime"].dt.date.max()
    with_stock = score_bond_features(bars, stock_bars=bars, as_of=target)
    without_stock = score_bond_features(bars, stock_bars=None, as_of=target)
    assert with_stock["data_coverage"] > without_stock["data_coverage"]
    assert with_stock["score"] >= without_stock["score"]


def _audit_bars():
    frames = []
    dates = pd.bdate_range("2026-11-23", periods=5)
    for day_i, day in enumerate(dates):
        base = 100 + day_i * 0.4
        for slot in range(15):
            ts = pd.Timestamp(day).replace(hour=9, minute=45) + pd.Timedelta(minutes=15 * slot)
            px = base + slot * 0.03
            frames.append({
                "datetime": ts, "open": px, "high": px + 0.12,
                "low": px - 0.12, "close": px + 0.04, "volume": 900 + slot * 10,
            })
    # 追加下一个交易日的行情，专供结果评价；不能进入前一日的信号输入。
    next_day = dates[-1] + pd.offsets.BDay(1)
    for slot in range(15):
        ts = pd.Timestamp(next_day).replace(hour=9, minute=45) + pd.Timedelta(minutes=15 * slot)
        px = 103 + slot * 0.02
        frames.append({
            "datetime": ts, "open": px, "high": px + 0.15,
            "low": px - 0.10, "close": px + 0.05, "volume": 1100,
        })
    return pd.DataFrame(frames)


def test_scan_run_persists_all_universe_rows_and_signal_time_source(monkeypatch):
    import sqlite3
    from stock_analysis import strength_scan

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
      CREATE TABLE universe(code TEXT PRIMARY KEY,name TEXT,stock_code TEXT);
      CREATE TABLE bond_profile(code TEXT PRIMARY KEY,status TEXT,stock_code TEXT);
      CREATE TABLE minute_bar(asset TEXT,code TEXT,period TEXT,dt TEXT);
      CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT);
      INSERT INTO universe VALUES('123001','样例转债',NULL);
      INSERT INTO universe VALUES('123002','无数据转债',NULL);
    """)
    bars = _audit_bars()
    target = bars["datetime"].dt.date.unique()[-2]
    monkeypatch.setattr(strength_scan.store, "connect", lambda: conn)
    monkeypatch.setattr(strength_scan.store, "load_daily_page", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(
        strength_scan, "_load_bars",
        lambda asset, code, limit=240: bars.copy() if asset == "bond" and code == "123001"
        else pd.DataFrame(),
    )

    result = strength_scan.scan_local_strength(top_n=1, as_of=target.isoformat())
    assert result["universe_count"] == 2
    assert result["selected_count"] == 1
    saved = strength_scan.get_scan_run(result["run_id"], include_source=True)
    assert len(saved["items"]) == 2  # 未入选/缺行情标的也必须留档
    candidate = next(x for x in saved["items"] if x["code"] == "123001")
    target_rows = [x for x in candidate["source_data"]["bond_15m"] if x["datetime"].startswith(target.isoformat())]
    assert len(target_rows) == 1
    assert pd.Timestamp(target_rows[0]["datetime"]).strftime("%H:%M") == "09:45"
    assert candidate["source_sha256"]
    missing = next(x for x in saved["items"] if x["code"] == "123002")
    assert missing["skip_reason"] == "缺少转债15分钟数据"
    assert missing["source_sha256"]
    assert strength_scan.export_scan_run(result["run_id"])["export_schema"].endswith("v1")


def test_scan_outcomes_are_saved_separately_from_signal_inputs(monkeypatch):
    import sqlite3
    from stock_analysis import strength_scan

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
      CREATE TABLE universe(code TEXT PRIMARY KEY,name TEXT,stock_code TEXT);
      CREATE TABLE bond_profile(code TEXT PRIMARY KEY,status TEXT,stock_code TEXT);
      CREATE TABLE minute_bar(asset TEXT,code TEXT,period TEXT,dt TEXT);
      CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT);
      INSERT INTO universe VALUES('123001','样例转债',NULL);
    """)
    bars = _audit_bars()
    target = bars["datetime"].dt.date.unique()[-2]
    monkeypatch.setattr(strength_scan.store, "connect", lambda: conn)
    monkeypatch.setattr(strength_scan.store, "load_daily_page", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(
        strength_scan, "_load_bars",
        lambda asset, code, limit=240: bars.copy() if asset == "bond" and code == "123001"
        else pd.DataFrame(),
    )
    result = strength_scan.scan_local_strength(top_n=1, as_of=target.isoformat())
    before = strength_scan.get_scan_run(result["run_id"], include_source=True)
    signal_source = next(x for x in before["items"] if x["eligible"])["source_data"]["bond_15m"]
    assert all(not x["datetime"].startswith(target.isoformat()) or pd.Timestamp(x["datetime"]).strftime("%H:%M") == "09:45"
               for x in signal_source)

    evaluated = strength_scan.evaluate_scan_run(result["run_id"])
    item = next(x for x in evaluated["items"] if x["eligible"])
    assert item["outcome"]["same_day_max_favorable_pct"] is not None
    after = strength_scan.get_scan_run(result["run_id"], include_source=True)
    after_item = next(x for x in after["items"] if x["eligible"])
    assert after_item["source_sha256"] == next(x for x in before["items"] if x["eligible"])["source_sha256"]
    assert after_item["outcome_sha256"]
    assert after_item["outcome"]["evaluation_rule"].startswith("以09:45")


def test_human_feedback_is_saved_and_included_in_export(monkeypatch):
    import sqlite3
    from stock_analysis import strength_scan

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(strength_scan.store, "connect", lambda: conn)
    strength_scan._ensure_audit_tables(conn)
    strength_scan._store_scan_run({
        "run_id": "feedback-run", "as_of": "2026-11-27",
        "started_at": "2026-11-27T09:45:00+08:00",
        "finished_at": "2026-11-27T09:45:02+08:00",
        "status": "completed", "algorithm_version": "test",
        "code_revision": "abc", "top_n": 1, "universe_count": 1,
        "scanned_count": 1, "eligible_count": 1, "selected_count": 1,
        "readiness": {}, "config": {}, "summary": {},
    }, [{
        "code": "123001", "name": "样例", "stock_code": None,
        "eligible": True, "score": 80, "data_coverage": 1,
        "result": {"eligible": True}, "source_data": {"bond_15m": []},
    }], {})

    feedback = strength_scan.save_scan_feedback(
        "feedback-run", "123001", "false_positive", "正股走弱，转债冲高回落"
    )
    exported = strength_scan.export_scan_run("feedback-run")
    assert feedback["feedback_type"] == "false_positive"
    assert exported["feedback"][0]["notes"] == "正股走弱，转债冲高回落"
    assert exported["items"][0]["source_data"]["bond_15m"] == []


def test_strength_candidates_require_current_15m_macd_red_zone():
    bars = _bars(days=5)
    target = bars["datetime"].dt.date.max()
    red = score_bond_features(bars, as_of=target)
    assert red["eligible"] is True
    assert red["macd_zone"] == "red"

    # 对价格序列做镜像变换，构造相反的下降动能；MACD柱应进入绿区并被硬性排除。
    green_bars = bars.copy()
    green_bars["open"] = 300 - bars["open"]
    green_bars["close"] = 300 - bars["close"]
    green_bars["high"] = 300 - bars["low"]
    green_bars["low"] = 300 - bars["high"]
    green = score_bond_features(green_bars, as_of=target)
    assert green["eligible"] is False
    assert green["macd_zone"] == "green"
    assert "绿区" in green["reason"]
