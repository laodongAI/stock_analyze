import pytest

from application.services.fusion_strategy_definition import (
    FusionStrategyDefinitionError, FusionStrategyDefinitionService,
)


class Catalog:
    def __init__(self):
        self.saved = None

    def save(self, *args):
        self.saved = args
        return {"strategy_id": args[0], "version": 1}


def service():
    catalog = Catalog()
    ensured = []
    app = FusionStrategyDefinitionService(
        catalog=catalog, validate_config=lambda config: {"validated": config},
        default_stop_loss=0.03, default_take_profit=0.08,
        ensure_research_presets=lambda: ensured.append(True) or {"created": 2},
        new_id=lambda: "fusion-id-123",
    )
    return app, catalog, ensured


def test_save_normalizes_execution_and_creates_immutable_version():
    app, catalog, _ = service()
    result = app.save({"name": "  rebound  ", "description": " note ",
                       "config": {"entry": "macd"}})
    assert result == {"strategy_id": "fusion-id-123", "version": 1, "ok": True}
    assert catalog.saved == (
        "fusion-id-123", "rebound", "note", {"validated": {"entry": "macd"}},
        {"cash": 100000.0, "stop_loss": 0.03, "take_profit": 0.08,
         "max_hold_bars": 12, "intraday_only": True, "cost_model": "BOND_COST",
         "fill_rule": "signal_after_bar_close_next_executable_open"},
    )


@pytest.mark.parametrize("payload,message", [
    ({"name": "", "config": {}}, "策略名称不能为空"),
    ({"name": "valid", "config": {}, "execution": []}, "execution必须是对象"),
    ({"name": "valid", "config": {}, "execution": {"cash": 10}}, "回测资金"),
    ({"name": "valid", "config": {}, "execution": {"stop_loss": 0.8}}, "止损"),
    ({"name": "valid", "config": {}, "execution": {"max_hold_bars": 0}}, "最长持有"),
    ({"name": "valid", "config": {}, "strategy_id": "bad"}, "strategy_id格式"),
])
def test_save_rejects_invalid_definition_and_execution(payload, message):
    app, catalog, _ = service()
    with pytest.raises(FusionStrategyDefinitionError, match=message):
        app.save(payload)
    assert catalog.saved is None


def test_research_presets_are_idempotency_delegate_to_legacy_catalog_adapter():
    app, _, ensured = service()
    assert app.ensure_presets() == {"created": 2}
    assert ensured == [True]
