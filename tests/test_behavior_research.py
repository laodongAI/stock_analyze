# -*- coding: utf-8 -*-
"""个券画像和自主规律发现的离线测试。"""
import numpy as np
import pandas as pd

from stock_analysis.behavior_research import (
    _discover_double_bottom,
    _discover_opening_fade,
    _discover_relative_weakness,
    discover_bond_patterns,
    extract_intraday_features,
)


def _bars(days=3, bars_per_day=24, start="2026-01-05"):
    rows = []
    dates = pd.bdate_range(start, periods=days)
    price = 100.0
    for day_no, day in enumerate(dates):
        for i in range(bars_per_day):
            dt = day + pd.Timedelta(hours=9, minutes=30 + i * 5)
            change = 0.0008 * np.sin(i / 2) + (0.0002 if i % 4 else -0.0003)
            open_price = price
            price = max(1, price * (1 + change))
            rows.append({
                "datetime": dt, "open": open_price, "high": max(open_price, price) * 1.001,
                "low": min(open_price, price) * 0.999, "close": price,
                "volume": 1000 + (i % 5) * 100,
            })
    return pd.DataFrame(rows)


def test_feature_extractor_requires_minimum_history():
    bars, summary = extract_intraday_features(_bars(days=1, bars_per_day=10))
    assert bars.empty
    assert summary["available"] is False


def test_feature_extractor_produces_causal_indicators_and_profile():
    bars, summary = extract_intraday_features(_bars())
    assert summary["available"] is True
    assert summary["trading_days"] == 3
    assert {"ret_3", "volume_ratio", "ma20", "macd_turn_up", "kdj_turn_up"} <= set(bars.columns)
    assert summary["source_as_of"] == str(bars["datetime"].iloc[-1])
    # 成交量基准不包含当前 bar。
    assert pd.isna(bars.loc[0, "volume_base"])


def test_opening_gap_fade_discovery_uses_prior_close_and_first_three_bars():
    rows = []
    day1 = pd.Timestamp("2026-01-05 09:30")
    price = 100.0
    for i in range(20):
        p = 100 + i * 0.01
        rows.append({"datetime": day1 + pd.Timedelta(minutes=5*i), "open": p,
                     "high": p+0.1, "low": p-0.1, "close": p, "volume": 1000})
    day2 = pd.Timestamp("2026-01-06 09:30")
    vals = [102.0, 101.4, 100.8, 100.7, 100.9, 101.0, 101.2, 101.1, 101.3, 101.5,
            101.6, 101.7, 101.8, 101.9, 102.0, 102.1, 102.2, 102.3, 102.4, 102.5]
    for i, p in enumerate(vals):
        rows.append({"datetime": day2 + pd.Timedelta(minutes=5*i), "open": p+0.05,
                     "high": p+0.1, "low": p-0.1, "close": p, "volume": 1000})
    bars, _ = extract_intraday_features(pd.DataFrame(rows))
    result = _discover_opening_fade(bars)
    assert result["sample_count"] >= 1


def test_relative_weakness_handles_aligned_stock_minute_bars():
    bond = _bars(days=2, bars_per_day=24)
    stock = bond.copy()
    stock["close"] = stock["close"] * (1 - np.arange(len(stock)) * 0.0008)
    stock["open"] = stock["close"] * 1.001
    stock["high"] = stock["close"] * 1.002
    stock["low"] = stock["close"] * 0.998
    bond_features, _ = extract_intraday_features(bond)
    result = _discover_relative_weakness(bond_features, stock)
    assert "sample_count" in result
    assert result["sample_count"] >= 0


def test_discovery_candidates_are_never_auto_validated():
    candidates = discover_bond_patterns("123456", _bars(days=5, bars_per_day=24))
    assert all(item["status"] == "research" for item in candidates)
    assert all(item["validation"]["validated"] is False for item in candidates)
    assert all(item["validation"]["reason"] for item in candidates)


def test_double_bottom_discovery_returns_structured_evidence_for_flat_series():
    bars, _ = extract_intraday_features(_bars(days=2, bars_per_day=24))
    result = _discover_double_bottom(bars)
    assert "sample_count" in result



def test_market_tick_reconstruction_builds_five_minute_ohlcv(monkeypatch):
    import sqlite3
    from stock_analysis import behavior_research

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE market_tick(ts TEXT,code TEXT,price REAL,volume REAL,stock_code TEXT,stock_price REAL)")
    conn.executemany(
        "INSERT INTO market_tick VALUES (?,?,?,?,?,?)",
        [
            ("2026-01-05 09:30:00", "123456", 100.0, 100.0, "600000", 10.0),
            ("2026-01-05 09:30:10", "123456", 101.0, 110.0, "600000", 10.1),
            ("2026-01-05 09:34:50", "123456", 100.5, 125.0, "600000", 10.2),
            ("2026-01-05 09:35:00", "123456", 102.0, 140.0, "600000", 10.3),
        ],
    )
    monkeypatch.setattr(behavior_research.store, "connect", lambda: conn)
    bars = behavior_research._ticks_to_bars("123456")
    assert len(bars) == 2
    assert bars.iloc[0]["open"] == 100.0
    assert bars.iloc[0]["high"] == 101.0
    assert bars.iloc[0]["low"] == 100.0
    assert bars.iloc[0]["close"] == 100.5
    assert bars.iloc[0]["volume"] == 125.0
    assert bars.iloc[1]["close"] == 102.0
    assert bars.iloc[1]["volume"] == 15.0


def test_stock_tick_reconstruction_aggregates_duplicate_bond_stock_quotes(monkeypatch):
    import sqlite3
    from stock_analysis import behavior_research

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE market_tick(ts TEXT,code TEXT,price REAL,volume REAL,stock_code TEXT,stock_price REAL)")
    conn.executemany(
        "INSERT INTO market_tick VALUES (?,?,?,?,?,?)",
        [
            ("2026-01-05 09:30:00", "123456", 100.0, 10.0, "600000", 10.0),
            ("2026-01-05 09:30:00", "123457", 101.0, 20.0, "600000", 10.0),
            ("2026-01-05 09:35:00", "123456", 100.5, 15.0, "600000", 10.2),
        ],
    )
    monkeypatch.setattr(behavior_research.store, "connect", lambda: conn)
    bars = behavior_research._ticks_to_bars("600000", price_column="stock_price")
    assert len(bars) == 2
    assert bars.iloc[0]["close"] == 10.0
    assert bars.iloc[1]["close"] == 10.2



def test_time_ordered_oos_validation_requires_train_and_test_samples():
    from stock_analysis.behavior_research import evaluate_event_samples

    events = [
        {"signal_time": "2026-01-%02d 10:00" % (1 + i), "return_6": 0.012, "max_adverse_6": -0.003}
        for i in range(50)
    ]
    result = evaluate_event_samples(events, cost_bps=30, min_train=20, min_test=20)
    assert result["status"] == "oos_passed_pending_cross_bond"
    assert result["train_count"] == 30
    assert result["test_count"] == 20
    assert result["global_rule_promotion_allowed"] is False
    assert result["out_of_sample"]["mean_return_6_net"] > 0


def test_oos_validation_rejects_negative_after_cost_holdout():
    from stock_analysis.behavior_research import evaluate_event_samples

    events = []
    for i in range(30):
        events.append({
            "signal_time": "2026-01-%02d 10:00" % (i + 1),
            "return_6": 0.01 if i < 20 else 0.001,
            "max_adverse_6": -0.005,
        })
    result = evaluate_event_samples(events, cost_bps=30, min_train=10, min_test=10)
    assert result["status"] == "research"
    assert result["out_of_sample"]["mean_return_6_net"] < 0
    assert result["global_rule_promotion_allowed"] is False


def test_oos_validation_marks_small_samples_insufficient():
    from stock_analysis.behavior_research import evaluate_event_samples

    result = evaluate_event_samples([
        {"signal_time": "2026-01-%02d" % (i + 1), "return_6": 0.02, "max_adverse_6": -0.01}
        for i in range(20)
    ], min_train=20, min_test=20)
    assert result["status"] == "insufficient_evidence"



def test_auto_feature_miner_discovers_non_predefined_patterns():
    from stock_analysis.behavior_research import _mine_feature_patterns

    rows = []
    price = 100.0
    dates = pd.bdate_range("2026-02-02", periods=10)
    for day in dates:
        for i in range(24):
            dt = day + pd.Timedelta(hours=9, minutes=30 + i * 5)
            price *= 1.003
            rows.append({
                "datetime": dt, "open": price * 0.999,
                "high": price * 1.002, "low": price * 0.998,
                "close": price, "volume": 1000 + (i % 3) * 100,
            })
    bars, summary = extract_intraday_features(pd.DataFrame(rows))
    assert summary["available"] is True
    discovered = _mine_feature_patterns(bars, min_events=2, max_candidates=30)
    assert discovered
    assert any("ma20_above" in key.split("+") for key in discovered)
    assert all(item["discovery_kind"] == "automatic_feature_combination" for item in discovered.values())

def test_auto_discovered_pattern_can_be_validated(monkeypatch):
    """auto: 前缀候选必须进入自动特征挖掘分支，而不是被固定规则白名单拒绝。"""
    import sqlite3
    from stock_analysis import behavior_research

    bars = _bars(days=5, bars_per_day=24)
    events = [
        {"signal_time": "2026-03-%02d 10:00" % (i + 1),
         "return_6": 0.012, "max_adverse_6": -0.003}
        for i in range(50)
    ]
    evidence = {"sample_count": 50, "events": events}
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE market_tick(stock_code TEXT, ts TEXT)"
    )
    conn.execute(
        "CREATE TABLE universe(code TEXT PRIMARY KEY, stock_code TEXT)"
    )
    conn.execute("INSERT INTO universe VALUES ('123456', '')")
    monkeypatch.setattr(behavior_research.store, "connect", lambda: conn)
    monkeypatch.setattr(
        behavior_research, "_load_research_bars",
        lambda code: (bars, "test_fixture"),
    )
    monkeypatch.setattr(
        behavior_research, "_mine_feature_patterns",
        lambda prepared: {"ma20_rising+macd_bull": evidence},
    )

    result = behavior_research.validate_bond_candidate(
        "123456", "auto:ma20_rising+macd_bull", cost_bps=10
    )
    assert result["pattern_key"] == "auto:ma20_rising+macd_bull"
    assert result["event_count"] == 50
    assert result["status"] == "oos_passed_pending_cross_bond"

def test_forward_metrics_reports_mfe_mae_and_payoff_quality():
    from stock_analysis.behavior_research import _forward_metrics

    bars = _bars(days=1, bars_per_day=24)
    # 构造信号后的六根bar具有明确的有利/不利区间。
    bars.loc[6:11, "high"] = bars.loc[5, "close"] * 1.02
    bars.loc[6:11, "low"] = bars.loc[5, "close"] * 0.99
    bars.loc[11, "close"] = bars.loc[5, "close"] * 1.01
    result = _forward_metrics(bars, [5])
    assert result["sample_count"] == 1
    event = result["events"][0]
    assert event["max_favorable_6"] > 0
    assert event["max_adverse_6"] < 0
    assert result["mean_max_favorable_6"] == event["max_favorable_6"]
    assert result["mean_max_adverse_6"] == event["max_adverse_6"]
    assert result["expectancy_6"] == result["mean_return_6"]
    assert result["gross_only"] is True
    assert result["cost_model_included"] is False


def test_candidate_list_reports_equal_weight_cross_bond_discovery(monkeypatch):
    import sqlite3
    from stock_analysis import behavior_research

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE market_tick(stock_code TEXT, ts TEXT)")
    behavior_research._ensure_tables = behavior_research._ensure_tables
    monkeypatch.setattr(behavior_research.store, "connect", lambda: conn)
    evidence = {
        "mean_max_favorable_6": 0.02, "mean_max_adverse_6": -0.01,
        "average_win_6": 0.03, "average_loss_6": -0.015,
        "profit_factor_6": 2.0, "payoff_ratio_6": 2.0, "expectancy_6": 0.01,
    }
    rows = [
        ("a", "110001", "auto:ma20_rising", 100, 0.6, 0.01, -0.01, "2026-01-01", "research", evidence, "2026-01-01"),
        ("b", "110002", "auto:ma20_rising", 10, 0.5, -0.02, -0.03, "2026-01-01", "research", evidence, "2026-01-01"),
        ("c", "110001", "auto:ma20_rising", 100, 0.6, 0.01, 0.02, "2026-01-02", "research", evidence, "2026-01-02"),
    ]
    for cid, code, key, n, win, r3, r6, asof, status, ev, discovered in rows:
        conn.execute(
            """INSERT INTO behavior_discovery_candidate
               (candidate_id,code,timeframe,discovered_at,source_as_of,discovery_version,
                pattern_key,sample_count,win_rate,mean_return_3,mean_return_6,
                median_return_6,mean_max_drawdown,status,evidence_json)
               VALUES (?,?, '5',?,?,1,?,?,?,?,?,?, -0.01,?,?)""",
            (cid, code, discovered, asof, key, n, win, r3, r6, r6, status,
             __import__("json").dumps(ev)),
        )
    result = behavior_research.list_research_candidates(limit=10)
    latest = next(item for item in result if item["code"] == "110001")
    assert latest["mean_return_6"] == 0.02
    assert latest["quality"]["profit_factor_6"] == 2.0
    assert latest["cross_bond_discovery"]["bond_count"] == 2
    assert latest["cross_bond_discovery"]["positive_bond_ratio"] == 0.5

