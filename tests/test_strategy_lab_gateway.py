from types import SimpleNamespace

from infrastructure.legacy.strategy_lab_gateway import LegacyStrategyLabGateway


def test_strategy_lab_gateway_exposes_only_required_registry_contract():
    calls = []
    module = SimpleNamespace(
        STRATEGIES={"demo": object()},
        registry_payload=lambda: [{"key": "demo"}],
        optimize_spec=lambda *args, **kwargs: calls.append(("optimize", args, kwargs)) or {"ok": True},
        walk_forward_spec=lambda *args, **kwargs: calls.append(("walk_forward", args, kwargs)) or {"ok": True},
        run_spec_multi=lambda *args, **kwargs: calls.append(("run", args, kwargs)) or {"ok": True},
        save_opt_run=lambda *args, **kwargs: 7,
        list_opt_runs=lambda limit: [{"id": limit}],
    )
    gateway = LegacyStrategyLabGateway(module)

    assert gateway.STRATEGIES is module.STRATEGIES
    assert gateway.registry_payload() == [{"key": "demo"}]
    assert gateway.optimize_spec("demo", {}) == {"ok": True}
    assert gateway.walk_forward_spec("demo", {}) == {"ok": True}
    assert gateway.run_spec_multi("demo", {}) == {"ok": True}
    assert gateway.save_opt_run({}, ["123456"]) == 7
    assert gateway.list_opt_runs(12) == [{"id": 12}]
    assert [call[0] for call in calls] == ["optimize", "walk_forward", "run"]
