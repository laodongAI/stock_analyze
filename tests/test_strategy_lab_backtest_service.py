import pandas as pd
import pytest

from application.services.strategy_lab_backtest import (
    StrategyLabBacktestService,
    StrategyLabRequestError,
)


class _Spec:
    key = "demo"
    timeframe = "daily"
    needs_macro = False


class _Registry:
    STRATEGIES = {"demo": _Spec()}

    def registry_payload(self):
        return [{"key": "demo"}]

    def run_spec_multi(self, key, data, *, params, ctx_map, cash):
        return {"strategy": key, "codes": list(data), "cash": cash, "contexts": ctx_map}


def _service():
    frame = pd.DataFrame({"close": [100.0] * 45})
    return StrategyLabBacktestService(
        strategy_registry=_Registry(),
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
