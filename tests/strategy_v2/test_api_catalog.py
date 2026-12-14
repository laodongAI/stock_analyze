import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.strategy_v2.api.router import (
    bp,
    list_features, list_nodes, list_operators, validate_expression,
    start_strategy_backtest,
)


def test_node_catalog_api_returns_versioned_builtin_nodes() -> None:
    response = list_nodes(category=None)
    assert response["ok"] is True
    assert len(response["nodes"]) >= 4
    assert all(node["version"] == 1 for node in response["nodes"])


def test_node_catalog_direct_call_uses_python_defaults() -> None:
    # FastAPI Query metadata must not leak into direct application-layer calls.
    response = list_nodes()
    assert response["ok"] is True
    assert response["nodes"]


def test_node_catalog_http_route_resolves_query_defaults() -> None:
    app = FastAPI()
    app.include_router(bp)
    response = TestClient(app).get("/api/v2/strategy/nodes")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["nodes"]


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


def test_node_catalog_exposes_contract_and_lifecycle_metadata() -> None:
    response = list_nodes(category="momentum", q="MACD", status="published")
    assert response["ok"] is True
    node = next(item for item in response["nodes"] if item["node_id"] == "indicator.macd_hist.gt")
    assert node["status"] == "published"
    assert node["test_status"] == "not_run"
    assert node["input_units"] == {"macd_hist": "price"}
    assert node["quality_requirements"] == ["completed_bar", "fresh_feature", "warmup_complete"]
    assert node["formula"]


def test_node_catalog_filters_by_output_type_and_timeframe() -> None:
    response = list_nodes(category=None, timeframe="15m", output_type="boolean", status="published")
    assert response["nodes"]
    assert all(item["output_type"] == "boolean" for item in response["nodes"])
    assert all("15m" in item["required_timeframes"] for item in response["nodes"])


def test_backtest_start_api_rejects_client_supplied_market_contexts() -> None:
    payload = {
        "snapshot_id": "snapshot-1", "code": "123001", "timeframe": "5m",
        "start": "2026-04-01T10:00:00+08:00",
        "end": "2026-04-01T11:00:00+08:00",
        "account_name": "api-test", "starting_cash": 100000,
        "contexts": [{"symbol": "123001", "features": {"macd_hist": 999}}],
    }
    with pytest.raises(HTTPException) as raised:
        start_strategy_backtest(payload)
    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "CLIENT_MARKET_DATA_FORBIDDEN"
