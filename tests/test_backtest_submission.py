from datetime import datetime, timezone

import pytest

from backend.strategy_v2.application.backtest_submission import (
    BacktestSubmissionError,
    BacktestSubmissionService,
)


class _Suites:
    def __init__(self):
        self.snapshot = {"snapshot_id": "snap-1"}
        self.created = []

    def get_snapshot(self, snapshot_id):
        assert snapshot_id == "snap-1"
        return self.snapshot

    def create_research_snapshot(self, suite_id, version):
        self.created.append((suite_id, version))
        return self.snapshot


class _Jobs:
    def __init__(self):
        self.payload = None
        self.key = None

    def create_job(self, *, payload, idempotency_key):
        self.payload, self.key = payload, idempotency_key
        return {"job_id": "job-1", "run_id": "run-1", "status": "queued"}


class _Runs:
    def __init__(self):
        self.run_args = None

    @staticmethod
    def _validate_snapshot(snapshot):
        assert snapshot["snapshot_id"] == "snap-1"

    def run(self, **kwargs):
        self.run_args = kwargs
        return {"run_id": "run-1", "status": "completed"}


def _service():
    suites, jobs, runs = _Suites(), _Jobs(), _Runs()
    return BacktestSubmissionService(
        suite_repository=suites, job_repository=jobs, run_service=runs,
    ), suites, jobs, runs


def _base():
    return {
        "snapshot_id": "snap-1", "code": "123001", "timeframe": "5m",
        "start": "2026-01-01T09:30:00+08:00",
        "end": "2026-01-02T15:00:00+08:00",
        "account_name": "test", "starting_cash": 100000,
    }


def test_enqueue_freezes_snapshot_and_preserves_idempotency_payload():
    service, _, jobs, _ = _service()
    payload = {**_base(), "idempotency_key": "retry-1"}
    job = service.enqueue(payload)
    assert job["job_id"] == "job-1"
    assert jobs.key == "retry-1"
    assert jobs.payload["snapshot_id"] == "snap-1"
    assert jobs.payload["code"] == "123001"


def test_enqueue_rejects_client_supplied_market_data():
    service, _, _, _ = _service()
    with pytest.raises(BacktestSubmissionError) as error:
        service.enqueue({**_base(), "idempotency_key": "retry-1", "contexts": []})
    assert error.value.detail["code"] == "CLIENT_MARKET_DATA_FORBIDDEN"
    assert error.value.detail["fields"] == ["contexts"]


def test_enqueue_rejects_ambiguous_snapshot_source():
    service, _, _, _ = _service()
    with pytest.raises(BacktestSubmissionError) as error:
        service.enqueue({
            **_base(), "suite_id": "suite-1", "suite_version": 1,
            "idempotency_key": "retry-1",
        })
    assert error.value.detail["code"] == "BACKTEST_SNAPSHOT_AMBIGUOUS"


def test_run_requires_timezone_aware_datetimes():
    service, _, _, _ = _service()
    payload = {**_base(), "start": datetime(2026, 1, 1, 9, 30)}
    with pytest.raises(ValueError, match="必须包含时区"):
        service.run(payload)


def test_run_delegates_only_server_owned_run_parameters():
    service, _, _, runs = _service()
    result = service.run(_base())
    assert result["status"] == "completed"
    assert runs.run_args["snapshot_id"] == "snap-1"
    assert runs.run_args["code"] == "123001"
    assert runs.run_args["start"].tzinfo is not None
