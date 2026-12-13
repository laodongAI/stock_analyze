from __future__ import annotations

from backend.strategy_v2.api.router import diff_strategy_versions, get_strategy_dependency_graph
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def _expression(threshold: float, feature: str = "macd_hist"):
    return {"type": "operator", "op": "AND", "args": [
        {"type": "operator", "op": "EQ", "args": [
            {"type": "feature", "key": "bond_rating"},
            {"type": "literal", "value": "AA"},
        ]},
        {"type": "node", "node_id": f"indicator.{feature}.gt" if feature == "macd_hist" else f"indicator.{feature}.lt", "version": 1,
         "params": {"threshold": threshold}},
    ]}


def test_version_diff_and_dependency_graph_include_required_timeframes(tmp_path, monkeypatch):
    path = str(tmp_path / "strategy-v2.db")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", path)
    repository = SQLiteStrategyRepository(path)
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    first_expression = _expression(0)
    first_validation = checker.validate(first_expression).as_dict()
    first = repository.create_asset(
        name="test buy", strategy_type="buy", expression=first_expression,
        validation=first_validation, metadata={"editor": "test"},
    )
    second_expression = _expression(20.2, "kdj_j")
    second_validation = checker.validate(second_expression).as_dict()
    second = repository.create_version(
        first["asset_id"], expression=second_expression,
        validation=second_validation, metadata={"editor": "test", "reviewed": True},
    )
    diff = diff_strategy_versions(first["asset_id"], 2, compare_to=1)
    assert diff["from_hash"] == first["content_hash"]
    assert diff["to_hash"] == second["content_hash"]
    assert any(item["path"].endswith("threshold") for item in diff["changes"])
    assert diff["dependencies"]["added"]["required_timeframes"] == []
    assert diff["dependencies"]["added"]["feature_dependencies"] == ["kdj_j"]
    assert diff["dependencies"]["removed"]["feature_dependencies"] == ["macd_hist"]
    assert diff["dependencies"]["added"]["node_dependencies"] == [{"node_id": "indicator.kdj_j.lt", "version": 1}]
    assert diff["dependencies"]["removed"]["node_dependencies"] == [{"node_id": "indicator.macd_hist.gt", "version": 1}]
    graph = get_strategy_dependency_graph(first["asset_id"], version=1)
    kinds = {node["kind"] for node in graph["nodes"]}
    assert {"strategy", "node", "feature", "timeframe"}.issubset(kinds)
