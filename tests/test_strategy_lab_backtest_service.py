from dataclasses import dataclass

import pandas as pd
import pytest

from application.services.strategy_lab_optimization import StrategyLabOptimizationService
from application.services.strategy_lab_backtest import (
    StrategyLabBacktestService,
    StrategyLabRequestError,
)


class _Spec:
    key = "demo"
    name = "Demo strategy"
    timeframe = "daily"
    needs_macro = False
    optimizable = True
    kind = "trade"
    params = {} 
    min_trades = 1

    def defaults(self):
        return {}


@dataclass(frozen=True)
class _Cost:
    slippage: float = 0.001
    commission: float = 0.001


class _Registry:
    STRATEGIES = {"demo": _Spec()}

    def registry_payload(self):
        return [{"key": "demo"}]

    def list_opt_runs(self, limit):
        return [{"run_id": 1}][:limit]

    def run_spec_multi(self, key, data, *, params, ctx_map, cash):
        return {"strategy": key, "codes": list(data), "cash": cash, "contexts": ctx_map}

    def optimize_spec(self, key, data, *, cash, split, ctx_map, max_evals):
        return {"strategy": key, "codes": list(data), "cash": cash, "split": split}

    def save_opt_run(self, result, codes):
        return 42

    def evaluate_parameters(self, spec, data, cuts, params, context, cash, cost):
        return {
            "train": {"n": 3, "mean_ret": 0.01, "t_stat": 2.5, "total_return": 0.03},
            "test": {"n": 2, "mean_ret": 0.02, "t_stat": 2.1, "total_return": 0.04},
        }

    def scan_event_parameters(self, spec, data, context, max_evals):
        return {"strategy": spec.key, "kind": "event", "evaluated": 1}


def _service():
    frame = pd.DataFrame({
        "datetime": pd.date_range("2026-01-01", periods=160, freq="min"),
        "close": [100.0] * 160,
    })
    registry = _Registry()
    optimization = StrategyLabOptimizationService(
        registry=registry, evaluate_parameters=registry.evaluate_parameters,
        cost=_Cost(), event_scanner=registry.scan_event_parameters,
    )
    return StrategyLabBacktestService(
        strategy_registry=registry,
        optimization_service=optimization,
        fetch_bond_daily=lambda code: frame,
        fetch_bond_kline=lambda code, period: frame,
        fetch_index_kline=lambda code, period: None,
        bond_stock_mapping=lambda code: {},
        fetch_stock_kline=lambda code, period: None,
        macro_history=lambda: None,
    )


def test_strategy_lab_backtest_service_runs_registered_multi_bond_strategy():
    result = _service().run({
        "strategy": "demo", "codes": ["123001", "123002"], "cash": 100000,
        "params": {},
    })
    assert result["strategy"] == "demo"
    assert result["codes"] == ["123001", "123002"]
    assert result["skipped"] == []


def test_strategy_lab_backtest_service_preserves_request_validation():
    service = _service()
    with pytest.raises(StrategyLabRequestError, match="未知策略"):
        service.run({"strategy": "unknown", "codes": ["123001"]})
    with pytest.raises(StrategyLabRequestError, match="代码必须是6位数字"):
        service.run({"strategy": "demo", "codes": ["bad"]})



def test_strategy_lab_optimization_and_walk_forward_are_application_use_cases():
    service = _service()
    optimized = service.optimize({
        "strategy": "demo", "codes": ["123001", "123002"],
        "cash": 100000, "split": 0.7, "max_evals": 20,
    })
    assert optimized["strategy"] == "demo"
    assert optimized["run_id"] == 42
    assert optimized["skipped"] == []
    assert [guard["name"] for guard in optimized["guards"]] == [
        "样本量", "样本外收益", "参数稳定性", "费用敏感性", "统计显著性",
    ]
    assert optimized["stress_test"]["mean_ret"] == 0.02

    walked = service.walk_forward({
        "strategy": "demo", "codes": ["123001", "123002"],
        "cash": 100000, "n_splits": 4, "initial_train_ratio": 0.5,
    })
    assert walked["strategy"] == "demo"
    assert walked["method"] == "expanding_window"
    assert walked["n_splits"] == 4
    assert len(walked["folds"]) >= 2
    assert walked["skipped"] == []


def test_strategy_lab_optimization_and_walk_forward_validate_parameters():
    service = _service()
    with pytest.raises(StrategyLabRequestError, match="训练占比"):
        service.optimize({"strategy": "demo", "codes": ["123001"], "split": 0.95})
    with pytest.raises(StrategyLabRequestError, match="滚动窗口数"):
        service.walk_forward({"strategy": "demo", "codes": ["123001"], "n_splits": 1})



def test_strategy_lab_history_query_bounds_limit():
    service = _service()
    assert service.history(20)["runs"] == [{"run_id": 1}]
    with pytest.raises(StrategyLabRequestError, match="有效整数"):
        service.history("bad")


def test_event_only_optimization_remains_a_statistics_scan():
    registry = _Registry()
    event_spec = _Spec()
    event_spec.kind = "event"
    registry.STRATEGIES["event_demo"] = event_spec
    optimization = StrategyLabOptimizationService(
        registry=registry, evaluate_parameters=registry.evaluate_parameters,
        cost=_Cost(), event_scanner=registry.scan_event_parameters,
    )
    result = optimization.optimize("event_demo", {"123001": pd.DataFrame({
        "datetime": pd.date_range("2026-01-01", periods=80, freq="min"),
        "close": [100.0] * 80,
    })})
    assert result == {"strategy": "demo", "kind": "event", "evaluated": 1}
