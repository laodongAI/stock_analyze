from backend.strategy_v2.domain.builtin_nodes import build_builtin_registry
from backend.strategy_v2.domain.expressions import EvaluationContext, ExpressionEvaluator, TruthValue


def test_builtin_registry_exposes_versioned_nodes() -> None:
    registry = build_builtin_registry()
    nodes = registry.list_definitions()
    assert len(nodes) == 4
    assert all(node.version == 1 for node in nodes)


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
        "__meta__": {"closed_bar": True, "fresh": True, "warmup_complete": True,
                     "feature_units": {"macd_hist": "price", "kdj_j": "index"},
                     "feature_validity": {"macd_hist": True, "kdj_j": True}},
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
