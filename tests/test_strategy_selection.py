from __future__ import annotations

import sqlite3

import pytest
import pandas as pd

from stock_analysis import strategy_repository as repo
from stock_analysis import strategy_selection
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion


@pytest.fixture
def memory_store(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""
        CREATE TABLE daily_bar (
            asset TEXT NOT NULL, code TEXT NOT NULL, date TEXT NOT NULL,
            close REAL, high REAL, low REAL, volume REAL
        )
    """)
    monkeypatch.setattr(repo.store, "connect", lambda: conn)
    yield conn
    conn.close()


def _build_assets():
    definitions = {
        "selection": {"target_count": 10, "filters": {
            "min_amount": 20, "min_price": 90, "max_price": 150,
            "max_premium": 30, "min_history_days": 0, "require_stock_linkage": True,
        }, "ranking": {"weights": {"amount": .3, "relative_strength": .25,
                                    "support": .2, "momentum": .15, "volume": .1}}},
        "buy": {"entry_rules": {"macd": "positive"}},
        "sell": {"exit_rules": {"stop_loss_pct": .02}},
        "risk": {"risk_rules": {"max_trade_risk_ratio": .02}},
    }
    refs = {}
    kinds = {"selection": StrategyKind.SELECTION, "buy": StrategyKind.BUY,
             "sell": StrategyKind.SELL, "risk": StrategyKind.RISK}
    for key, kind in kinds.items():
        strategy_id = "pool." + key
        repo.create_version(StrategyVersion(
            strategy_id=strategy_id, version=1, kind=kind,
            lifecycle=StrategyLifecycle.RESEARCH, definition=definitions[key],
        ), key, actor="test")
        refs[key] = {"strategy_id": strategy_id, "version": 1}
    account = {"initial_cash": 100000, "max_single_position_pct": 15,
               "max_total_exposure_pct": 60, "max_trade_loss_pct": 2, "max_drawdown_pct": 8}
    for combo_id in ("pool.combo.a", "pool.combo.b"):
        repo.create_four_part_combination_version(combo_id, combo_id, "", 1, refs, account, actor="test")
    repo.create_four_part_combination_version(
        "pool.combo.a", "pool.combo.a", "", 2, refs, account,
        parent_version=1, actor="test", reason="selection version isolation",
    )
    return refs


def _candidate(code: str, amount: float):
    return {
        "code": code, "name": "债券" + code, "price": 110, "amount": amount,
        "premium": 12, "stock_linkage": "bond_stock_both_up", "profile_known": True,
        "score": 50, "score_parts": {
            "liquidity": 10, "stock_strength": 8, "stock_linkage_15m": 4,
            "kdj_15m": 10, "bond_momentum": 6, "rebound": 8,
            "macd_acceleration_15m": 8, "macd_5m": 5, "volume": 8,
        },
        "reasons": ["15分钟MACD红区", "正股联动向上"],
    }


def test_combination_pools_are_isolated_and_keep_exclusion_reasons(memory_store, monkeypatch, tmp_path):
    _build_assets()
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", str(tmp_path / "strategy-v2.db"))
    candidates = [_candidate(f"{i:06d}", 10 if i == 1 else 30) for i in range(1, 13)]
    monkeypatch.setattr(strategy_selection, "_fetch_spot", lambda: object())
    monkeypatch.setattr(strategy_selection.paper_watchlist, "rank_watchlist_candidates",
                        lambda spot, limit=100: {
                            "candidates": candidates, "excluded": [], "as_of": "2026-12-07T09:45:00+08:00",
                            "rule_version": "unit-test",
                        })

    first = strategy_selection.run_combination_selection("pool.combo.a", 1)
    second = strategy_selection.run_combination_selection("pool.combo.b", 1)
    assert first["selected_count"] == 10
    assert first["excluded_count"] == 2
    assert first["monitor_pool_snapshot_id"]
    from backend.strategy_v2.infrastructure.monitor_pool_repository import MonitorPoolRepository
    monitor = MonitorPoolRepository(str(tmp_path / "strategy-v2.db")).get_snapshot(
        first["monitor_pool_snapshot_id"]
    )
    assert monitor["member_count"] == 12
    assert sum(item["membership"] == "selected" for item in monitor["members"]) == 10
    assert sum(item["membership"] == "excluded" for item in monitor["members"]) == 2
    assert first["state"] == "ready"
    assert first["run_id"] != second["run_id"]

    pool_a_before = strategy_selection.get_combination_selection_pool("pool.combo.a")
    pool_b = strategy_selection.get_combination_selection_pool("pool.combo.b")
    assert pool_a_before["current"]["combination_id"] == "pool.combo.a"
    assert pool_b["current"]["combination_id"] == "pool.combo.b"
    assert len(pool_a_before["current"]["items"]) == 12
    assert len(pool_a_before["current"]["selected_items"]) == 10
    assert len(pool_a_before["current"]["excluded_items"]) == 2
    ranked_out = next(item for item in pool_a_before["current"]["excluded_items"]
                      if item["code"] == "000012")
    assert "未进入前10名" in "；".join(ranked_out["reasons"])
    hard_excluded = next(item for item in pool_a_before["current"]["excluded_items"]
                         if item["code"] == "000001")
    assert "成交额低于策略下限" in "；".join(hard_excluded["reasons"])
    assert strategy_selection.get_combination_selection_pool("pool.combo.a", 2)["current"] is None

    monkeypatch.setattr(strategy_selection.paper_watchlist, "rank_watchlist_candidates",
                        lambda spot, limit=100: {
                            "candidates": list(reversed(candidates)), "excluded": [],
                            "as_of": "2026-12-08T09:45:00+08:00", "rule_version": "unit-test-v2",
                        })
    third = strategy_selection.run_combination_selection("pool.combo.a", 1)
    pool_a = strategy_selection.get_combination_selection_pool("pool.combo.a", 1)
    assert pool_a["current"]["run_id"] == third["run_id"]
    third_monitor = MonitorPoolRepository(str(tmp_path / "strategy-v2.db")).get_snapshot(
        third["monitor_pool_snapshot_id"]
    )
    assert third_monitor["transitions"]
    assert {item["transition_type"] for item in third_monitor["transitions"]} >= {
        "membership_changed", "attributes_changed",
    }
    # 2026-12-12 适配（根因）：commit 6a5c5183 起新契约把「未进入前10名」的落选候选
    # 也计入 excluded_count（run_combination_selection: excluded_count =
    # len(persisted_items) - len(selected)）。首轮断言已同步改为 2，但此处遗留了
    # 旧值 1。第三次运行候选反转后：000001 因成交额低于下限被硬性排除、
    # 000002 排名第11未进入前10名，共 2 条排除，故应为 2。
    assert pool_a["history"][0]["excluded_count"] == 2
    assert {change["change_type"] for change in pool_a["changes"]} >= {"entered", "removed", "rank_changed"}
    assert any(change["code"] == "000012" and change["change_type"] == "entered"
               for change in pool_a["changes"])
    assert any(change["code"] == "000002" and change["change_type"] == "removed"
               for change in pool_a["changes"])

    review = strategy_selection.review_combination_selection_run("pool.combo.a", first["run_id"])
    assert len(review["candidates"]) == 12
    excluded = next(row for row in review["candidates"] if row["code"] == "000001")
    assert excluded["selected"] is False
    assert "成交额低于策略下限" in excluded["snapshot"]["reasons"]


def test_combination_pool_rejects_missing_or_wrong_selection_reference(memory_store):
    refs = {
        "selection": {"strategy_id": "missing.selection", "version": 1},
        "buy": {"strategy_id": "missing.buy", "version": 1},
        "sell": {"strategy_id": "missing.sell", "version": 1},
        "risk": {"strategy_id": "missing.risk", "version": 1},
    }
    repo.create_version(StrategyVersion(
        strategy_id="missing.buy", version=1, kind=StrategyKind.BUY,
        lifecycle=StrategyLifecycle.RESEARCH, definition={"entry_rules": {"macd": True}},
    ), "buy")
    with pytest.raises(ValueError, match="选债策略版本不存在"):
        strategy_repository = repo
        strategy_repository.create_four_part_combination_version(
            "pool.invalid", "invalid", "", 1, refs,
            {"initial_cash": 100000}, actor="test",
        )



def test_weighted_score_respects_individual_rule_toggles():
    item = {"score_parts": {
        "liquidity": 12, "opening_15m_strength": 10, "stock_strength": 10, "stock_linkage_15m": 4,
        "kdj_15m": 10, "second_bottom_15m": 4, "bond_momentum": 8,
        "rebound": 10, "macd_acceleration_15m": 10, "macd_5m": 6,
        "volume": 10, "prior_2day_price_volume": 10,
        "higher_high_higher_low": 10,
    }}
    weights = {"amount": .2, "relative_strength": .2, "support": .15,
               "momentum": .15, "volume": .1, "prior_2day": .1, "structure": .1}
    full = strategy_selection._weighted_score(item, weights, {})
    no_second_bottom = strategy_selection._weighted_score(
        item, weights, {"second_bottom_confirmation": False}
    )
    no_kdj = strategy_selection._weighted_score(
        item, weights, {"kdj_bottom_turn": False}
    )
    no_structure = strategy_selection._weighted_score(
        item, weights, {"higher_high_higher_low": False}
    )
    no_opening = strategy_selection._weighted_score(
        item, weights, {"opening_15m_strength": False}
    )
    assert full > no_second_bottom
    assert full > no_kdj
    assert full > no_structure
    assert full > no_opening
    # Disabling second-bottom confirmation must not disable the KDJ bottom-turn score.
    # 2026-12-08 适配：新评分对 kdj/second_bottom 按各自上限独立归一，second_bottom
    # 的边际贡献（10/10）大于 kdj（10/12），原「no_second_bottom > no_kdj」的大小
    # 比较不再成立。恢复本用例本意——开关独立性：仅关 second_bottom 的得分必须仍
    # 高于同时关闭两者的得分，证明 KDJ 抄底分未被连带清零。
    both_off = strategy_selection._weighted_score(
        item, weights, {"second_bottom_confirmation": False, "kdj_bottom_turn": False}
    )
    assert no_second_bottom > both_off


def test_schema_migrates_existing_pool_run_table(memory_store):
    memory_store.execute("""
        CREATE TABLE strategy_combo_selection_run (
            run_id TEXT PRIMARY KEY, combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL, selection_strategy_id TEXT NOT NULL,
            selection_version INTEGER NOT NULL, as_of TEXT NOT NULL,
            rule_version TEXT NOT NULL, candidate_count INTEGER NOT NULL DEFAULT 0,
            selected_count INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        )
    """)
    memory_store.commit()
    strategy_selection.ensure_schema()
    columns = {row[1] for row in memory_store.execute(
        "PRAGMA table_info(strategy_combo_selection_run)"
    )}
    assert "excluded_count" in columns
    assert "market_state" in columns


def test_forward_performance_uses_only_future_completed_daily_bars(monkeypatch):
    frame = pd.DataFrame([
        {"date": "2026-12-07", "close": 110, "high": 112, "low": 108, "volume": 1000},
        {"date": "2026-12-08", "close": 111, "high": 114, "low": 109, "volume": 1200},
        {"date": "2026-12-09", "close": 108, "high": 112, "low": 106, "volume": 900},
        {"date": "2026-12-10", "close": 115, "high": 118, "low": 107, "volume": 1600},
        {"date": "2026-12-11", "close": 116, "high": 119, "low": 113, "volume": 1500},
        {"date": "2026-12-14", "close": 120, "high": 122, "low": 115, "volume": 1800},
    ])
    monkeypatch.setattr(strategy_selection.store, "load_daily", lambda asset, code: frame)
    result = strategy_selection._forward_performance(
        "123456", 100, "2026-12-07T09:45:00+08:00"
    )
    assert result["horizons"]["1d"]["state"] == "ready"
    assert result["horizons"]["1d"]["close_return_pct"] == 11.0
    assert result["horizons"]["3d"]["close_return_pct"] == 15.0
    assert result["horizons"]["5d"]["close_return_pct"] == 20.0
    assert result["horizons"]["5d"]["max_return_pct"] == 22.0
    assert result["horizons"]["5d"]["min_return_pct"] == 6.0


def test_forward_performance_marks_unfinished_horizons_pending(monkeypatch):
    frame = pd.DataFrame([
        {"date": "2026-12-08", "close": 101, "high": 103, "low": 99},
        {"date": "2026-12-09", "close": 102, "high": 104, "low": 100},
    ])
    monkeypatch.setattr(strategy_selection.store, "load_daily", lambda asset, code: frame)
    result = strategy_selection._forward_performance(
        "123456", 100, "2026-12-07T09:45:00+08:00"
    )
    assert result["horizons"]["1d"]["state"] == "ready"
    assert result["horizons"]["3d"]["state"] == "pending"
    assert result["horizons"]["5d"]["state"] == "pending"


def test_forward_performance_batch_reads_all_bonds_from_daily_store(memory_store):
    memory_store.executemany(
        "INSERT INTO daily_bar(asset,code,date,close,high,low) VALUES(?,?,?,?,?,?)",
        [
            ("bond", "111111", "2026-12-08", 101, 103, 99),
            ("bond", "111111", "2026-12-09", 102, 104, 100),
            ("bond", "222222", "2026-12-08", 98, 100, 95),
            ("bond", "222222", "2026-12-09", 97, 99, 94),
        ],
    )
    memory_store.commit()
    candidates = [
        {"code": "111111", "snapshot": {"price": 100}},
        {"code": "222222", "snapshot": {"price": 100}},
    ]
    from infrastructure.persistence.repositories.v1_market_bars import (
        SQLiteV1MarketBarRepository,
    )
    market_bars = SQLiteV1MarketBarRepository(lambda: memory_store)
    monkeypatch.setattr(
        strategy_selection.store, "_get_market_bar_repository", lambda: market_bars,
    )
    result = strategy_selection._forward_performance_batch(
        candidates, "2026-12-07T09:45:00+08:00"
    )
    assert result["111111"]["horizons"]["1d"]["close_return_pct"] == 1.0
    assert result["222222"]["horizons"]["1d"]["close_return_pct"] == -2.0
    assert result["111111"]["horizons"]["3d"]["state"] == "pending"


def test_market_regime_filter_fails_closed_and_persists_detected_state(memory_store, monkeypatch, tmp_path):
    refs = _build_assets()
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", str(tmp_path / "strategy-v2.db"))
    repo.create_version(StrategyVersion(
        strategy_id="pool.selection.regime", version=1, kind=StrategyKind.SELECTION,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition={
            "target_count": 10,
            "filters": {"min_amount": 20, "min_price": 90, "max_price": 150,
                        "max_premium": 30, "min_history_days": 0, "require_stock_linkage": True},
            "factors": {"market_regime": True},
            "market_states": ["bear"],
            "ranking": {"weights": {"amount": .2, "relative_strength": .2, "support": .15,
                                     "momentum": .15, "volume": .1, "prior_2day": .1, "structure": .1}},
        },
    ), "市场过滤测试", actor="test")
    regime_refs = {**refs, "selection": {"strategy_id": "pool.selection.regime", "version": 1}}
    repo.create_four_part_combination_version(
        "pool.combo.regime", "市场过滤组合", "", 1, regime_refs,
        {"initial_cash": 100000, "max_single_position_pct": 15,
         "max_total_exposure_pct": 60, "max_trade_loss_pct": 2, "max_drawdown_pct": 8},
        actor="test",
    )
    monkeypatch.setattr(strategy_selection, "_fetch_spot", lambda: object())
    monkeypatch.setattr(strategy_selection.paper_watchlist, "rank_watchlist_candidates",
        lambda spot, limit=100: {
            "candidates": [_candidate(f"{i:06d}", 30) for i in range(1, 11)],
            "excluded": [], "as_of": "2026-12-07T09:45:00+08:00", "rule_version": "unit-test",
        })
    monkeypatch.setattr("stock_analysis.fusion_paper_engine.growth_index_market_gate", lambda: {
        "available": True, "buy_environment": True, "risk_off": False,
        "five_minute_warning": False, "reason": "创业板指红区放量",
    })
    result = strategy_selection.run_combination_selection("pool.combo.regime", 1)
    assert result["market_state"] == "bull"
    assert result["selected_count"] == 0
    assert result["state"] == "insufficient_candidates"
    pool = strategy_selection.get_combination_selection_pool("pool.combo.regime", 1)
    assert pool["current"]["market_state"] == "bull"
    assert pool["current"]["excluded_count"] == 10
