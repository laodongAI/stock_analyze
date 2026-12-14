from __future__ import annotations

import sqlite3

import pytest

from backend.strategy_v2.infrastructure.backtest_job_repository import (
    BacktestJobConflict, BacktestJobRepository,
)


def test_job_submission_is_durable_and_idempotent(tmp_path):
    path = str(tmp_path / "jobs.db")
    repository = BacktestJobRepository(path)
    first = repository.create_job(
        payload={"snapshot_id": "snapshot-1", "code": "123001", "timeframe": "5m"},
        idempotency_key="request-1",
    )
    repeated = repository.create_job(
        payload={"snapshot_id": "snapshot-1", "code": "123001", "timeframe": "5m"},
        idempotency_key="request-1",
    )
    assert first["job_id"] == repeated["job_id"]
    assert first["status"] == "queued"
    assert repository.get_job(first["job_id"])["payload"]["code"] == "123001"

    with pytest.raises(BacktestJobConflict, match="不同的回测请求"):
        repository.create_job(
            payload={"snapshot_id": "snapshot-1", "code": "123002"},
            idempotency_key="request-1",
        )

    reopened = BacktestJobRepository(path)
    assert reopened.get_job(first["job_id"])["status"] == "queued"


def test_claim_is_exclusive_and_terminal_result_requires_lease_owner(tmp_path):
    repository = BacktestJobRepository(str(tmp_path / "jobs.db"))
    job = repository.create_job(
        payload={"snapshot_id": "snapshot-1"}, idempotency_key="request-1",
    )
    claimed = repository.claim_next(worker_id="worker-a", lease_seconds=30)
    assert claimed["job_id"] == job["job_id"]
    assert claimed["status"] == "running"
    assert claimed["attempt_count"] == 1
    assert repository.claim_next(worker_id="worker-b") is None

    with pytest.raises(BacktestJobConflict, match="不属于当前 Worker"):
        repository.finish(
            job["job_id"], worker_id="worker-b", status="succeeded",
            result={"report_id": "report-1"},
        )

    finished = repository.finish(
        job["job_id"], worker_id="worker-a", status="succeeded",
        result={"report_id": "report-1"},
    )
    assert finished["status"] == "succeeded"
    assert finished["result"]["report_id"] == "report-1"
    assert finished["lease_owner"] is None


def test_expired_lease_can_be_reclaimed_and_old_worker_is_fenced(tmp_path):
    path = str(tmp_path / "jobs.db")
    repository = BacktestJobRepository(path)
    job = repository.create_job(
        payload={"snapshot_id": "snapshot-1"}, idempotency_key="request-1",
        max_attempts=2,
    )
    first = repository.claim_next(worker_id="worker-a", lease_seconds=30)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE strategy_backtest_jobs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE job_id=?",
            (job["job_id"],),
        )

    second = repository.claim_next(worker_id="worker-b", lease_seconds=30)
    assert second["job_id"] == job["job_id"]
    assert second["attempt_count"] == 2
    assert second["lease_owner"] == "worker-b"

    with pytest.raises(BacktestJobConflict):
        repository.finish(
            job["job_id"], worker_id="worker-a", status="succeeded",
        )
    assert repository.finish(
        job["job_id"], worker_id="worker-b", status="blocked",
        result={"reason": "preflight"},
    )["status"] == "blocked"


def test_retry_policy_and_lease_exhaustion_are_bounded(tmp_path):
    path = str(tmp_path / "jobs.db")
    repository = BacktestJobRepository(path)
    job = repository.create_job(
        payload={"snapshot_id": "snapshot-1"}, idempotency_key="request-1",
        max_attempts=2,
    )
    repository.claim_next(worker_id="worker-a", lease_seconds=30)
    retried = repository.fail_or_retry(
        job["job_id"], worker_id="worker-a", error_code="TEMP",
        error_message="temporary", retryable=True,
    )
    assert retried["status"] == "queued"
    assert retried["attempt_count"] == 1

    repository.claim_next(worker_id="worker-b", lease_seconds=30)
    failed = repository.fail_or_retry(
        job["job_id"], worker_id="worker-b", error_code="TEMP",
        error_message="retry exhausted", retryable=True,
    )
    assert failed["status"] == "failed"
    assert failed["attempt_count"] == 2
    assert repository.claim_next(worker_id="worker-c") is None


def test_job_events_are_append_only(tmp_path):
    path = str(tmp_path / "jobs.db")
    repository = BacktestJobRepository(path)
    job = repository.create_job(
        payload={"snapshot_id": "snapshot-1"}, idempotency_key="request-1",
    )
    repository.claim_next(worker_id="worker-a")
    event_types = [event["event_type"] for event in repository.list_events(job["job_id"])]
    assert event_types == ["JOB_QUEUED", "JOB_CLAIMED"]

    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM strategy_backtest_job_events")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("UPDATE strategy_backtest_job_events SET event_type='tampered'")


def test_durable_queue_rejects_in_memory_database():
    with pytest.raises(ValueError, match="文件型 SQLite"):
        BacktestJobRepository(":memory:")


def test_lease_assertion_fences_expired_or_reclaimed_worker(tmp_path):
    path = str(tmp_path / "jobs.db")
    repository = BacktestJobRepository(path)
    job = repository.create_job(
        payload={"snapshot_id": "snapshot-lease"}, idempotency_key="lease-assertion",
    )
    repository.claim_next(worker_id="worker-a", lease_seconds=30)
    repository.assert_lease(job["job_id"], worker_id="worker-a")

    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE strategy_backtest_jobs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE job_id=?",
            (job["job_id"],),
        )
    with pytest.raises(BacktestJobConflict, match="租约已失效"):
        repository.assert_lease(job["job_id"], worker_id="worker-a")
