from __future__ import annotations

from datetime import datetime, timezone

from backend.strategy_v2.application import backtest_worker
from backend.strategy_v2.infrastructure.backtest_job_repository import BacktestJobRepository


class _CompletedService:
    def __init__(self, **kwargs):
        pass

    def run(self, **kwargs):
        kwargs["lease_guard"]()
        return {
            "run": {
                "run_id": kwargs["run_id"], "status": "completed",
                "report_id": "report-1", "error_code": None, "error_message": None,
            }
        }


class _InvalidRequestService:
    def __init__(self, **kwargs):
        pass

    def run(self, **kwargs):
        raise ValueError("invalid request")


def _enqueue(repository: BacktestJobRepository):
    return repository.create_job(
        idempotency_key="worker-test",
        payload={
            "snapshot_id": "snapshot-1", "code": "123001", "timeframe": "5m",
            "start": datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat(),
            "end": datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat(),
            "account_name": "test-account", "starting_cash": 100000,
        },
    )


def test_worker_executes_and_acknowledges_completed_run(tmp_path, monkeypatch):
    path = str(tmp_path / "jobs.db")
    repository = BacktestJobRepository(path)
    job = _enqueue(repository)
    monkeypatch.setattr(backtest_worker, "BacktestRunService", _CompletedService)

    assert backtest_worker.process_one_job(
        repository, worker_id="worker-test",
        strategy_database_path=path, market_database_path=str(tmp_path / "market.db"),
        lease_seconds=30,
    )
    finished = repository.get_job(job["job_id"])
    assert finished["status"] == "succeeded"
    assert finished["result"]["report_id"] == "report-1"


def test_worker_marks_deterministic_validation_error_non_retryable(tmp_path, monkeypatch):
    path = str(tmp_path / "jobs.db")
    repository = BacktestJobRepository(path)
    job = _enqueue(repository)
    monkeypatch.setattr(backtest_worker, "BacktestRunService", _InvalidRequestService)

    assert backtest_worker.process_one_job(
        repository, worker_id="worker-test",
        strategy_database_path=path, market_database_path=str(tmp_path / "market.db"),
        lease_seconds=30,
    )
    failed = repository.get_job(job["job_id"])
    assert failed["status"] == "failed"
    assert failed["attempt_count"] == 1
    assert failed["error_code"] == "ValueError"
