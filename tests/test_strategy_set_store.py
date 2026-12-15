# -*- coding: utf-8 -*-
"""策略集存储层：不可变版本、运行配置、模拟账本的落库与幂等性。"""
from __future__ import annotations

from dataclasses import replace

import pytest

from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_store as rs_store


def _set(suffix: str):
    return replace(presets.preset("rs_node_kdj"), strategy_id=f"rs_t_{suffix}",
                   name=f"测试策略集{suffix}")


def test_versions_are_append_only_and_load_back():
    rs_store.ensure_schema()
    base = _set("ver")
    v1 = rs_store.save_version(base, actor="test", reason="首版", origin="preset")
    assert v1["version"] == 1 and v1["parent_version"] is None
    tuned = base.with_rules(base.rules.with_overrides(vol_ratio_min=1.4))
    v2 = rs_store.save_version(tuned, actor="evolution", reason="调参", parent_version=1,
                               change_summary=[{"param": "vol_ratio_min", "from": 1.25, "to": 1.4}],
                               attribution={"losses": 3})
    assert v2["version"] == 2 and v2["parent_version"] == 1
    loaded = rs_store.load_strategy_set("rs_t_ver", 2)
    assert loaded.rules.vol_ratio_min == 1.4 and loaded.strategy_id == "rs_t_ver"
    assert loaded == tuned
    assert rs_store.get_version("rs_t_ver")["version"] == 2            # 缺省取最新
    assert [r["version"] for r in rs_store.list_versions("rs_t_ver")] == [1, 2]
    record = rs_store.get_version("rs_t_ver", 2)
    assert record["change_summary"][0] == {"param": "vol_ratio_min", "from": 1.25, "to": 1.4}
    assert record["attribution"] == {"losses": 3} and record["origin"] == "evolution"
    assert rs_store.load_strategy_set("rs_t_ver", 9) is None
    assert rs_store.get_version("rs_t_nope") is None
    assert "rules" in record["definition"] and record["rules_digest"] == tuned.digest()
    with pytest.raises(TypeError):
        rs_store.save_version({"not": "a set"}, actor="x", reason="y")


def test_run_config_active_is_exclusive_and_paper_toggle():
    rs_store.ensure_schema()
    base = _set("cfg")
    rs_store.save_version(base, actor="test", reason="v1")
    rs_store.save_version(base.with_rules(base.rules.with_overrides(j_bottom=30.0)), actor="test", reason="v2")
    rs_store.ensure_run_config("rs_t_cfg", 1)
    rs_store.ensure_run_config("rs_t_cfg", 1)                          # 幂等
    assert rs_store.get_run_config("rs_t_cfg", 1) == {
        "strategy_id": "rs_t_cfg", "version": 1, "paper_enabled": False, "is_active": False,
        "updated_at": rs_store.get_run_config("rs_t_cfg", 1)["updated_at"], "updated_by": ""}
    rs_store.set_run_config("rs_t_cfg", 1, is_active=True, paper_enabled=True, updated_by="test")
    assert rs_store.active_versions()["rs_t_cfg"] == 1
    rs_store.set_run_config("rs_t_cfg", 2, is_active=True)
    assert rs_store.active_versions()["rs_t_cfg"] == 2                  # 主力唯一
    assert rs_store.get_run_config("rs_t_cfg", 1)["is_active"] is False
    assert rs_store.get_run_config("rs_t_cfg", 1)["paper_enabled"] is True
    assert [c["version"] for c in rs_store.paper_enabled_versions() if c["strategy_id"] == "rs_t_cfg"] == [1]
    rs_store.set_run_config("rs_t_cfg", 1, paper_enabled=False)
    assert rs_store.get_run_config("rs_t_cfg", 1)["paper_enabled"] is False
    # 缺省构造的运行配置：两个版本都未启用模拟、都非主力
    assert rs_store.get_run_config("rs_t_cfg", 2)["paper_enabled"] is False


def test_events_are_idempotent_by_deterministic_id():
    rs_store.ensure_schema()
    event = {"strategy_id": "rs_t_evt", "version": 1, "code": "110001", "event_type": "signal",
             "side": "BUY", "stage": "t1", "occurred_at": "2026-10-22 10:00:00", "price": 130.5,
             "quantity": 150.0, "reason": "试探", "detail": {"met": ["a"], "score": float("nan")}}
    assert rs_store.record_events([event, {**event, "event_type": "blocked", "category": "gate"}], "paper") == 2
    assert rs_store.record_events([event], "paper") == 0               # 重复写入被忽略
    assert rs_store.record_events([event], "replay") == 1              # 来源不同，各自记账
    rows = rs_store.list_events(source="paper", strategy_id="rs_t_evt")
    assert len(rows) == 2 and {r["event_type"] for r in rows} == {"signal", "blocked"}
    signal = next(r for r in rows if r["event_type"] == "signal")
    assert signal["day"] == "2026-10-22" and signal["detail"] == {"met": ["a"], "score": None}
    assert len(rs_store.list_events(source="paper", event_type="blocked")) == 1
    assert len(rs_store.list_events(source="paper", day="1999-01-01")) == 0


def test_fills_trades_and_metrics_roundtrip():
    rs_store.ensure_schema()
    fill = {"strategy_id": "rs_t_fill", "version": 1, "trade_id": "t1", "code": "110001", "side": "BUY",
            "stage": "t1", "signal_at": "2026-10-22 10:00:00", "bar_at": "2026-10-22 10:00:00",
            "bar_end": "2026-10-22 10:01:00", "price": 130.5, "reference_price": 130.4,
            "quantity": 100, "fee": 0.65, "reason": "试探", "detail": {"order_id": "o1"}, "day": "2026-10-22"}
    rs_store.record_fill(fill, "paper")
    rs_store.record_fill(fill, "paper")                                # 同一Bar只记一次
    rs_store.record_fill({**fill, "bar_end": "2026-10-22 10:02:00", "quantity": 50}, "paper")
    rows = rs_store.list_fills(source="paper", strategy_id="rs_t_fill", code="110001")
    assert sorted(r["quantity"] for r in rows) == [50, 100]
    assert rows[0]["detail"] == {"order_id": "o1"} and len(rs_store.list_fills(source="replay")) == 0
    trade = {"trade_id": "t1", "strategy_id": "rs_t_fill", "version": 1, "code": "110001",
             "entry_at": "2026-10-22 10:01:00", "exit_at": "2026-10-22 15:00:00", "entry_price": 130.5,
             "exit_price": 129.0, "quantity": 150, "pnl": -225.0, "ret": -0.0115, "entry_fee": 0.98,
             "exit_fee": 0.97, "bars_held": 58, "peak_close": 131.0, "max_gain": 0.0038,
             "exit_reason": "尾盘强平", "entry_reason": "试探", "stages": [{"stage": "t1"}],
             "day": "2026-10-22"}
    rs_store.record_trade({**trade, "trade_id": "t1", "pnl": 100.0}, "paper")
    rs_store.record_trade(trade, "paper")                              # REPLACE 覆盖同ID
    rs_store.record_trade({**trade, "trade_id": "t2", "pnl": 60.0, "ret": 0.002}, "paper")
    saved = rs_store.list_trades(source="paper", strategy_id="rs_t_fill", day="2026-10-22")
    assert [t["trade_id"] for t in saved] == ["t2", "t1"] and saved[1]["pnl"] == -225.0
    metrics = rs_store.trade_metrics("paper", "rs_t_fill", 1)
    assert metrics["trades"] == 2 and metrics["wins"] == 1 and metrics["win_rate"] == 0.5
    assert metrics["pnl"] == pytest.approx(-165.0) and metrics["fees"] == pytest.approx(3.9)
    assert rs_store.trading_days_with_trades("paper", "rs_t_fill", 1) == ["2026-10-22"]
    assert rs_store.trade_metrics("paper", "rs_t_fill", 1, day="1999-01-01")["trades"] == 0


def test_positions_orders_and_account_roundtrip():
    rs_store.ensure_schema()
    position = {"position_id": "p1", "strategy_id": "rs_t_pos", "version": 1, "code": "110001",
                "trade_id": "p1", "quantity": 150, "amount": 19575.0, "entry_fee": 0.98,
                "first_fill_at": "2026-10-22 10:01:00", "signal_at": "2026-10-22 10:00:00",
                "stage_index": 1, "peak_close": 131.0, "bars_held": 5, "entry_reasons": [{"stage": "t1"}],
                "status": "open", "opened_day": "2026-10-22"}
    rs_store.upsert_position(position)
    rs_store.upsert_position({**position, "quantity": 250, "amount": 32600.0, "stage_index": 2})
    rows = rs_store.list_positions("rs_t_pos", 1, status="open")
    assert len(rows) == 1 and rows[0]["quantity"] == 250 and rows[0]["entry_reasons"] == [{"stage": "t1"}]
    rs_store.upsert_position({**position, "status": "closed"})
    assert rs_store.list_positions("rs_t_pos", 1, status="open") == []
    assert len(rs_store.list_positions("rs_t_pos", 1, status=None)) == 1
    order = {"order_id": "o1", "strategy_id": "rs_t_pos", "version": 1, "code": "110001", "side": "BUY",
             "stage": "t1", "quantity": 250, "filled": 0, "signal_at": "2026-10-22 10:00:00",
             "expires_at": "2026-10-22 10:10:00", "status": "pending", "reason": "试探",
             "detail": {"price": 130.5}, "trade_id": "p1"}
    rs_store.upsert_order(order)
    rs_store.upsert_order({**order, "filled": 250, "status": "filled"})
    assert rs_store.list_orders("rs_t_pos", 1, status="pending") == []
    done = rs_store.list_orders("rs_t_pos", 1, status=None)
    assert done[0]["status"] == "filled" and done[0]["filled"] == 250 and done[0]["detail"] == {"price": 130.5}
    rs_store.save_account("rs_t_pos", 1, "paper", 987654.32, 1_000_000)
    assert rs_store.get_account("rs_t_pos", 1, "paper")["cash"] == pytest.approx(987654.32)
    assert rs_store.get_account("rs_t_pos", 1, "replay") is None


def test_backtest_review_and_iteration_records():
    rs_store.ensure_schema()
    results = {"sets": [{"strategy_id": "rs_t_bt", "version": 1, "metrics": {"total_return": 0.01}}]}
    rs_store.save_backtest("run1", bar_minutes=5, window_start="2026-10-05", window_end="2026-10-22",
                           days=12, universe=3, results=results, note="基线")
    record = rs_store.get_backtest("run1")
    assert record["run_id"] == "run1" and record["results"]["sets"][0]["version"] == 1
    assert rs_store.latest_backtest("rs_t_bt", 1)["metrics"] == {"total_return": 0.01}
    assert rs_store.latest_backtest("rs_t_bt", 2) is None and rs_store.get_backtest("nope") is None
    rs_store.save_review("2026-10-22", "rs_t_bt", 1, {"loss_causes": [], "missed_buys": []})
    assert rs_store.get_review("2026-10-22", "rs_t_bt", 1)["loss_causes"] == []
    assert rs_store.latest_review("rs_t_bt")["day"] == "2026-10-22"
    assert rs_store.get_review("1999-01-01", "rs_t_bt", 1) is None
    rs_store.save_iteration("it1", day="2026-10-22", strategy_id="rs_t_bt", from_version=1, to_version=2,
                            attribution={"x": 1}, candidates=[{"a": 1}], guards={"passed": True},
                            decision="promoted", note="")
    assert rs_store.get_iteration("it1")["to_version"] == 2
    assert [i["iteration_id"] for i in rs_store.list_iterations("rs_t_bt")] == ["it1"]
    assert rs_store.get_iteration("nope") is None



def test_builtin_preset_initialization_is_an_application_use_case():
    from application.services.strategy_set_preset_initializer import (
        initialize_builtin_strategy_set_presets,
    )

    class FakeRepository:
        def __init__(self):
            self.versions = {}
            self.configs = {}
            self.saved = []

        def get_version(self, strategy_id, version=None):
            return self.versions.get((strategy_id, version))

        def save_version(self, strategy_set, *, actor, reason, change_summary=None):
            self.saved.append((strategy_set.strategy_id, actor, reason))
            item = {"strategy_id": strategy_set.strategy_id, "version": 1}
            self.versions[(strategy_set.strategy_id, 1)] = item
            return item

        def get_run_config(self, strategy_id, version):
            return self.configs.get((strategy_id, version), {
                "strategy_id": strategy_id, "version": version, "updated_at": None,
            })

        def set_run_config(self, strategy_id, version, *, paper_enabled=None,
                           is_active=None, updated_by=""):
            item = {
                "strategy_id": strategy_id, "version": version,
                "paper_enabled": bool(paper_enabled), "is_active": bool(is_active),
                "updated_at": "2026-12-15T09:00:00", "updated_by": updated_by,
            }
            self.configs[(strategy_id, version)] = item
            return item

        def ensure_run_config(self, strategy_id, version):
            self.configs.setdefault((strategy_id, version), {
                "strategy_id": strategy_id, "version": version,
                "paper_enabled": False, "is_active": False,
                "updated_at": "2026-12-15T09:00:00", "updated_by": "",
            })

    repository = FakeRepository()
    first = initialize_builtin_strategy_set_presets(repository, presets.PRESETS)
    assert len(first["created"]) == len(presets.PRESETS)
    assert len(repository.saved) == len(presets.PRESETS)
    assert all(repository.configs[(item.strategy_id, 1)]["paper_enabled"]
               for item in presets.PRESETS)

    # Re-running is idempotent and does not reset an operator's disabled setting.
    repository.configs[("rs_node_kdj", 1)]["paper_enabled"] = False
    second = initialize_builtin_strategy_set_presets(repository, presets.PRESETS)
    assert second["created"] == []
    assert repository.configs[("rs_node_kdj", 1)]["paper_enabled"] is False


def test_preset_catalogue_contains_no_storage_implementation():
    import ast
    from pathlib import Path

    path = Path(__file__).parents[1] / "backend" / "stock_analysis" / "strategy_set_presets.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not any(name.endswith("strategy_set_store") for name in imported)
    assert not any(name.startswith("infrastructure") for name in imported)
