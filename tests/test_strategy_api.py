from __future__ import annotations

import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.routers import backtest
from stock_analysis import strategy_repository as repo
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion


def _client(monkeypatch):
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(repo.store, "connect", lambda: connection)
    app = FastAPI()
    app.include_router(backtest.bp)
    return TestClient(app), connection


def _create_strategy():
    return repo.create_version(
        StrategyVersion(
            strategy_id="api.trade",
            version=1,
            kind=StrategyKind.TRADING,
            lifecycle=StrategyLifecycle.DRAFT,
            definition={"entry": {"macd": "red"}, "risk": {"max_loss": 0.02}},
        ),
        "API测试策略",
        actor="api-test",
    )


def test_strategy_definition_read_routes(monkeypatch):
    client, _ = _client(monkeypatch)
    created = _create_strategy()

    detail = client.get("/api/strategy/definitions/api.trade")
    assert detail.status_code == 200
    assert detail.json()["digest"] == created["digest"]
    assert detail.json()["snapshot"]["definition"]["risk"]["max_loss"] == 0.02

    versions = client.get("/api/strategy/definitions/api.trade/versions?limit=10")
    assert versions.status_code == 200
    assert [item["version"] for item in versions.json()["versions"]] == [1]

    events = client.get("/api/strategy/definitions/api.trade/versions/1/events")
    assert events.status_code == 200
    assert events.json()["events"][0]["to_status"] == "draft"


def test_strategy_definition_routes_return_consistent_errors(monkeypatch):
    client, _ = _client(monkeypatch)

    missing = client.get("/api/strategy/definitions/not-found")
    assert missing.status_code == 400
    assert missing.json() == {"ok": False, "error": "未找到策略定义版本"}

    invalid_id = client.get("/api/strategy/definitions/bad%20id/versions")
    assert invalid_id.status_code == 400
    assert invalid_id.json()["ok"] is False

    invalid_limit = client.get("/api/strategy/definitions/api.trade/versions?limit=0")
    assert invalid_limit.status_code == 422


def test_strategy_lifecycle_audit_and_evidence_routes(monkeypatch):
    client, _ = _client(monkeypatch)
    _create_strategy()
    evidence = repo.register_validation_evidence(
        "api-bt-1", "api.trade", 1, "backtest", "backtest_run", "run-1",
        {"run_id": "run-1", "metrics": {"trades": 12}},
    )
    assert evidence["status"] == "valid"

    audit = client.get("/api/strategy/definitions/api.trade/versions/1/audit")
    assert audit.status_code == 200
    assert audit.json()["consistent"] is True

    evidence_response = client.get("/api/strategy/definitions/api.trade/versions/1/evidence")
    assert evidence_response.status_code == 200
    assert evidence_response.json()["evidence"][0]["evidence_id"] == "api-bt-1"
    assert evidence_response.json()["evidence"][0]["content_digest"]
