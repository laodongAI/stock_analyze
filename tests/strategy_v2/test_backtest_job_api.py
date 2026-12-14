from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.strategy_v2.api import router
from backend.strategy_v2.application.backtest_run_service import BacktestRunService
from backend.strategy_v2.infrastructure.backtest_job_repository import BacktestJobRepository


class _SuiteRepository:
    def get_snapshot(self, snapshot_id: str):
        return {"snapshot_id": snapshot_id}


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
    monkeypatch.setattr(router, "_suite_repository", lambda: _SuiteRepository())
    monkeypatch.setattr(router, "_backtest_jobs", lambda: repository)
    monkeypatch.setattr(BacktestRunService, "_validate_snapshot", staticmethod(lambda snapshot: None))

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
