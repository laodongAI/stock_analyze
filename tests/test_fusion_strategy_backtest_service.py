import pytest

from application.services.fusion_strategy_backtest import FusionStrategyBacktestService


def _service(bars=None):
    calls = {}
    service = FusionStrategyBacktestService(
        fetch_bond_bars=lambda code, period: bars if bars is not None else [1] * 30,
        fetch_stock_bars=lambda code, period: [2],
        bond_stock_mapping=lambda code: {"stock_code": "000001"},
        run_backtest=lambda *args, **kwargs: calls.update(args=args, kwargs=kwargs) or {"ok": True},
    )
    return service, calls


def test_fusion_strategy_backtest_service_validates_and_delegates_execution():
    service, calls = _service()
    result = service.run("123001", {"config": {"entry": True}, "intraday_only": False})
    assert result["ok"] is True
    assert calls["args"][1] == "123001"
    assert calls["kwargs"]["stock_bars"] == [2]
    assert calls["kwargs"]["intraday_only"] is False


def test_fusion_strategy_backtest_service_rejects_invalid_config_and_short_history():
    service, _ = _service()
    with pytest.raises(ValueError, match="config必须"):
        service.run("123001", {})
    short, _ = _service(bars=[1] * 10)
    with pytest.raises(ValueError, match="不足30根"):
        short.run("123001", {"config": {}})
