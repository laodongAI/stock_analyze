import pytest
import pandas as pd

from application.services.oversold_rebound_backtest import (
    OversoldReboundBacktestService,
    OversoldReboundValidationError,
)


class _Strategy:
    def run_oversold_rebound_backtest(self, *args, **kwargs):
        return {"kind": "single"}

    def run_oversold_rebound_portfolio(self, *args, **kwargs):
        return {"kind": "portfolio"}

    def run_oversold_rebound_cost_stress(self, *args, **kwargs):
        return {"kind": "cost"}

    def run_oversold_rebound_walk_forward(self, *args, **kwargs):
        return {"kind": "walk"}


def _service(bars=None, index=None):
    return OversoldReboundBacktestService(
        fetch_bond_bars=lambda code, period: bars if bars is not None else [1] * 220,
        fetch_index_daily=lambda code: index if index is not None else pd.DataFrame({"close": [1.0]}),
        strategy=_Strategy(), validate_code=lambda code: None,
    )


def test_oversold_rebound_service_exposes_all_application_use_cases():
    service = _service()
    assert service.run("123001", {})["kind"] == "single"
    assert service.portfolio({"codes": ["123001", "123002"]})["kind"] == "portfolio"
    assert service.cost_stress("123001", {})["kind"] == "cost"
    assert service.walk_forward("123001", {})["kind"] == "walk"


def test_oversold_rebound_service_preserves_explicit_validation_errors():
    service = _service(bars=[1] * 10)
    with pytest.raises(OversoldReboundValidationError, match="不足100根"):
        service.run("123001", {})
    with pytest.raises(OversoldReboundValidationError, match="2~10只"):
        _service().portfolio({"codes": ["123001"]})
