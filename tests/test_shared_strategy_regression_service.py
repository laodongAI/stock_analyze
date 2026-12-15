from types import SimpleNamespace

import pandas as pd
import pytest

from backend.application.services.shared_strategy_regression import SharedStrategyRegressionService


class _Gateway:
    def __init__(self):
        self.recorded = None
        self.executed = None
        self.definition = {
            "name": "fixture", "config": {"entry": True},
            "execution": {"paper_quantity": 200, "stop_loss_pct": 0.02},
            "risk": {},
        }

    def load_strategy(self, strategy_id, version):
        return self.definition

    def load_market_inputs(self, code):
        stamps = pd.date_range("2026-01-01 09:30", periods=60, freq="min")
        return {
            "bond_1m": pd.DataFrame({"datetime": stamps, "close": [100.0] * 60}),
            "stock_1m": None, "market_5m": None, "market_15m": None,
            "previous_day": None, "daily_bars": None,
        }

    def load_profile(self, code):
        return None, None

    def load_method_config(self, strategy_id, version):
        return None

    def execute(self, bars, **kwargs):
        self.executed = (bars, kwargs)
        return {
            "metrics": {"closed_trades": 1},
            "execution_model": {}, "data_range": {}, "bars": 60,
        }

    def record(self, *args, **kwargs):
        self.recorded = (args, kwargs)


def _body():
    return {"strategy_id": "s1", "strategy_version": 1}


def test_shared_regression_service_enforces_risk_and_records_result():
    gateway = _Gateway()
    service = SharedStrategyRegressionService(
        gateway, bond_cost=SimpleNamespace(commission=0.0005, min_commission=5, slippage=0.001),
    )
    result = service.run("123001", _body())
    assert result["strategy"]["strategy_id"] == "s1"
    assert result["execution_model"]["max_position_quantity"] == 200
    assert gateway.executed[1]["max_trade_risk_ratio"] == 0.02
    assert gateway.recorded[0][0] == "shared_intraday"


def test_shared_regression_service_rejects_strategy_without_stop_loss():
    gateway = _Gateway()
    gateway.definition["execution"] = {"paper_quantity": 200}
    service = SharedStrategyRegressionService(
        gateway, bond_cost=SimpleNamespace(commission=0.0005, min_commission=5, slippage=0.001),
    )
    with pytest.raises(ValueError, match="未配置止损比例"):
        service.run("123001", _body())
