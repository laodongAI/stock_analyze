from backend.strategy_v2.api.router import list_features, list_nodes, list_operators, validate_expression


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

def test_feature_catalog_exposes_static_types():
    response = list_features()
    assert response["ok"] is True
    features = {item["key"]: item["value_type"] for item in response["features"]}
    assert features["macd_hist"] == "number"
    assert features["is_redeem_risk"] == "boolean"


def test_expression_validation_api_returns_dependency_snapshot():
    response = validate_expression({"expression": {
        "type": "operator", "op": "GT",
        "args": [{"type": "feature", "key": "kdj_j"}, {"type": "literal", "value": 20}],
    }})
    assert response["ok"] is True
    assert response["validation"]["valid"] is True
    assert "kdj_j" in response["validation"]["feature_dependencies"]
