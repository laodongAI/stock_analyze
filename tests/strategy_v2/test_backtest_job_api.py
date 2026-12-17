from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.strategy_v2.api import router
from backend.strategy_v2.application.backtest_submission import BacktestSubmissionService
from backend.strategy_v2.infrastructure.backtest_job_repository import BacktestJobRepository


class _SuiteRepository:
    def get_snapshot(self, snapshot_id: str):
        return {"snapshot_id": snapshot_id}

    def create_research_snapshot(self, suite_id: str, version: int):
        return {
            "snapshot_id": f"research-{suite_id}-v{version}",
            "snapshot_type": "research",
            "suite_id": suite_id,
            "suite_version": version,
            "suite_hash": "suite-hash",
            "snapshot_hash": "snapshot-hash",
            "approval_id": None,
            "risk_report": None,
        }


class _RunService:
    @staticmethod
    def _validate_snapshot(_snapshot):
        return None


def _bind_submission(monkeypatch, repository, suite_repository=None):
    service = BacktestSubmissionService(
        suite_repository=suite_repository or _SuiteRepository(),
        job_repository=repository,
        run_service=_RunService(),
    )
    monkeypatch.setattr(router, "backtest_submission_service", lambda: service)
    return service


def _payload(**overrides):
    payload = {
        "snapshot_id": "snapshot-approved",
        "code": "123001",
        "timeframe": "5m",
        "start": "2026-04-01T10:00:00+08:00",
        "end": "2026-04-01T11:00:00+08:00",
        "account_name": "api-test",
        "starting_cash": 100000,
        "window_type": "in_sample",
        "idempotency_key": "api-request-1",
    }
    payload.update(overrides)
    return payload


def test_async_backtest_api_persists_job_and_returns_202_payload(tmp_path, monkeypatch):
    repository = BacktestJobRepository(str(tmp_path / "jobs.db"))
    _bind_submission(monkeypatch, repository)

    response = router.enqueue_strategy_backtest(_payload())
    assert response["ok"] is True
    assert response["status"] == "queued"
    assert response["job_id"] == response["run_id"]
    assert repository.get_job(response["job_id"])["payload"]["snapshot_id"] == "snapshot-approved"


def test_async_backtest_api_idempotency_and_client_market_data_rejection(tmp_path, monkeypatch):
    repository = BacktestJobRepository(str(tmp_path / "jobs.db"))
    monkeypatch.setattr(router, "_suite_repository", lambda: _SuiteRepository())
    monkeypatch.setattr(router, "_backtest_jobs", lambda: repository)
    monkeypatch.setattr(BacktestRunService, "_validate_snapshot", staticmethod(lambda snapshot: None))

    first = router.enqueue_strategy_backtest(_payload())
    repeated = router.enqueue_strategy_backtest(_payload())
    assert repeated["job_id"] == first["job_id"]

    with pytest.raises(HTTPException) as conflict:
        router.enqueue_strategy_backtest(_payload(code="123002"))
    assert conflict.value.status_code == 409

    with pytest.raises(HTTPException) as forbidden:
        router.enqueue_strategy_backtest(_payload(contexts=[{"future": True}]))
    assert forbidden.value.status_code == 422


def test_async_backtest_api_freezes_research_suite_and_enqueues_snapshot(tmp_path, monkeypatch):
    repository = BacktestJobRepository(str(tmp_path / "jobs.db"))
    suite_repository = _SuiteRepository()
    _bind_submission(monkeypatch, repository, suite_repository)

    response = router.enqueue_strategy_backtest(_payload(
        snapshot_id=None, suite_id="suite-research", suite_version=3,
    ))

    assert response["status"] == "queued"
    job = repository.get_job(response["job_id"])
    assert job["payload"]["snapshot_id"] == "research-suite-research-v3"
    assert "suite_id" not in job["payload"]
    assert "suite_version" not in job["payload"]


def test_async_backtest_api_rejects_partial_or_ambiguous_snapshot_selector(tmp_path, monkeypatch):
    repository = BacktestJobRepository(str(tmp_path / "jobs.db"))
    monkeypatch.setattr(router, "_suite_repository", lambda: _SuiteRepository())
    monkeypatch.setattr(router, "_backtest_jobs", lambda: repository)
    monkeypatch.setattr(BacktestRunService, "_validate_snapshot", staticmethod(lambda snapshot: None))

    with pytest.raises(HTTPException) as partial:
        router.enqueue_strategy_backtest(_payload(snapshot_id=None, suite_id="suite-only"))
    assert partial.value.status_code == 422

    with pytest.raises(HTTPException) as ambiguous:
        router.enqueue_strategy_backtest(_payload(suite_id="suite-extra", suite_version=2))
    assert ambiguous.value.status_code == 422
