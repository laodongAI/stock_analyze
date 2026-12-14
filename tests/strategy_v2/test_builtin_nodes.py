from backend.strategy_v2.domain.builtin_nodes import build_builtin_registry
from backend.strategy_v2.domain.expressions import EvaluationContext, ExpressionEvaluator, TruthValue
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker


def _meta(units):
    return {
        "closed_bar": True, "fresh": True, "warmup_complete": True,
        "feature_units": units,
        "feature_validity": {key: True for key in units},
    }


def test_builtin_registry_exposes_broad_versioned_node_catalog() -> None:
    registry = build_builtin_registry()
    nodes = registry.list_definitions()
    assert len(nodes) >= 45
    assert all(node.version == 1 and node.status == "published" for node in nodes)
    assert any(node.node_id == "indicator.macd_hist.gt" for node in nodes)
    assert any(node.node_id == "indicator.kdj_j.lt" for node in nodes)
    assert any(node.node_id == "indicator.rsi.lt" for node in nodes)
    assert any(node.node_id == "indicator.ma20.gt" for node in nodes)
    assert any(node.node_id == "indicator.premium_rate.lt" for node in nodes)
    assert any(node.node_id == "status.is_redeem_risk.is_true" for node in nodes)


def test_macd_and_kdj_nodes_evaluate_completed_feature_snapshot() -> None:
    evaluator = ExpressionEvaluator(build_builtin_registry())
    macd = {
        "type": "node", "node_id": "indicator.macd_hist.gt", "version": 1,
        "params": {"threshold": 0},
    }
    kdj = {
        "type": "node", "node_id": "indicator.kdj_j.lt", "version": 1,
        "params": {"threshold": 20},
    }
    context = EvaluationContext(features={
        "macd_hist": 0.15, "kdj_j": 17.2, "timeframe": "15m",
        "__meta__": _meta({"macd_hist": "price", "kdj_j": "index"}),
    })
    assert evaluator.evaluate(macd, context).truth is TruthValue.TRUE
    assert evaluator.evaluate(kdj, context).truth is TruthValue.TRUE


def test_missing_builtin_feature_returns_unknown_not_false() -> None:
    evaluator = ExpressionEvaluator(build_builtin_registry())
    expression = {
        "type": "node", "node_id": "indicator.macd_hist.gt", "version": 1, "params": {},
    }
    result = evaluator.evaluate(expression, EvaluationContext())
    assert result.truth is TruthValue.UNKNOWN


def test_bond_valuation_and_lifecycle_nodes_are_executable_and_typed() -> None:
    registry = build_builtin_registry()
    checker = ExpressionTypeChecker(registry)
    expression = {
        "type": "node", "node_id": "indicator.premium_rate.lt", "version": 1,
        "params": {"threshold": 0.25},
    }
    report = checker.validate(expression)
    assert report.valid
    assert ("indicator.premium_rate.lt", 1) in report.node_dependencies

    evaluator = ExpressionEvaluator(registry)
    suspended = {
        "type": "node", "node_id": "status.is_suspended.is_false", "version": 1,
        "params": {},
    }
    result = evaluator.evaluate(suspended, EvaluationContext(features={
        "is_suspended": False,
        "__meta__": _meta({"is_suspended": "status"}),
    }))
    assert result.truth is TruthValue.TRUE


def test_indicator_nodes_fail_closed_when_warmup_is_incomplete() -> None:
    evaluator = ExpressionEvaluator(build_builtin_registry())
    expression = {
        "type": "node", "node_id": "indicator.macd_hist.gt", "version": 1,
        "params": {"threshold": 0},
    }
    result = evaluator.evaluate(expression, EvaluationContext(features={
        "macd_hist": 0.5,
        "__meta__": {
            "closed_bar": True, "fresh": True, "warmup_complete": False,
            "feature_units": {"macd_hist": "price"},
            "feature_validity": {"macd_hist": True},
        },
    }))
    assert result.truth is TruthValue.UNKNOWN

def test_index_node_uses_its_own_freshness_and_warmup_contract() -> None:
    evaluator = ExpressionEvaluator(build_builtin_registry())
    expression = {
        "type": "node", "node_id": "indicator.index_macd_hist.gt", "version": 1,
        "params": {"threshold": 0},
    }
    base = {
        "index_macd_hist": 0.25,
        "__meta__": {
            "closed_bar": True, "fresh": False, "warmup_complete": False,
            "feature_units": {"index_macd_hist": "price"},
            "feature_validity": {"index_macd_hist": True},
            "feature_fresh": {"index_macd_hist": True},
            "feature_warmup_complete": {"index_macd_hist": True},
        },
    }
    assert evaluator.evaluate(expression, EvaluationContext(features=base)).truth is TruthValue.TRUE

    stale = {
        **base,
        "__meta__": {
            **base["__meta__"],
            "feature_fresh": {"index_macd_hist": False},
        },
    }
    assert evaluator.evaluate(expression, EvaluationContext(features=stale)).truth is TruthValue.UNKNOWN
