from backend.strategy_v2.api.router import list_nodes, list_operators


def test_node_catalog_api_returns_versioned_builtin_nodes() -> None:
    response = list_nodes(category=None)
    assert response["ok"] is True
    assert len(response["nodes"]) >= 4
    assert all(node["version"] == 1 for node in response["nodes"])


def test_operator_catalog_api_exposes_logic_and_comparison_groups() -> None:
    response = list_operators()
    assert response["ok"] is True
    values = {item["value"] for item in response["operators"]}
    assert {"AND", "OR", "NOT", "IN", "NOT_IN", "BETWEEN"} <= values
