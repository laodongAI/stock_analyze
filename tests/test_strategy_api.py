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


def test_paper_run_api_creates_and_lists_isolated_account(monkeypatch):
    from stock_analysis.strategy_domain import StrategyCombination

    client, _ = _client(monkeypatch)
    for strategy_id, kind in (("api.select", StrategyKind.SELECTION),
                              ("api.trade", StrategyKind.TRADING)):
        repo.create_version(
            StrategyVersion(strategy_id=strategy_id, version=1, kind=kind,
                            lifecycle=StrategyLifecycle.RESEARCH, definition={"id": strategy_id}),
            strategy_id, actor="api-test",
        )
        repo.transition_lifecycle(strategy_id, 1, StrategyLifecycle.BACKTEST_VALIDATED,
                                  "validator", "回测通过")
    combination = StrategyCombination(
        strategy_id="api.combo", name="API组合",
        selection_strategy_id="api.select", selection_version=1,
        trading_strategy_id="api.trade", trading_version=1,
    )
    repo.create_combination_version(combination, 1, actor="api-test")
    repo.transition_lifecycle("api.combo", 1, StrategyLifecycle.RESEARCH, "researcher", "研究")
    repo.transition_lifecycle("api.combo", 1, StrategyLifecycle.BACKTEST_VALIDATED, "validator", "回测")
    repo.transition_lifecycle("api.combo", 1, StrategyLifecycle.PAPER_VALIDATING, "operator", "模拟")

    created = client.post(
        "/api/strategy/definitions/api.combo/versions/1/paper-runs",
        json={"initial_cash": 150000, "created_by": "api-test"},
    )
    assert created.status_code == 200
    assert created.json()["state"] == "configured"
    assert created.json()["execution_connected"] is False

    listed = client.get("/api/strategy/definitions/api.combo/paper-runs")
    assert listed.status_code == 200
    assert len(listed.json()["instances"]) == 1
    assert listed.json()["instances"][0]["account_id"] == created.json()["account_id"]


def test_backtest_run_detail_returns_saved_report_snapshot(monkeypatch):
    client, _ = _client(monkeypatch)
    backtest._record_backtest_run(
        "strategy", "123001,123002", "15",
        {"total_return": 0.12, "max_drawdown": -0.04, "win_rate": 0.6, "trades": 18},
        strategy="typed-combo-v1",
        detail={"validation": {"oos_folds": 4}, "risk": {"max_loss": 0.02}},
    )
    history = client.get("/api/backtest/runs")
    assert history.status_code == 200
    run_id = history.json()["runs"][0]["id"]
    report = client.get(f"/api/backtest/runs/{run_id}")
    assert report.status_code == 200
    assert report.json()["report"]["validation"]["oos_folds"] == 4
