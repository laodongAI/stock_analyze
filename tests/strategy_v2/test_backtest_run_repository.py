from __future__ import annotations

import sqlite3

import pytest

from backend.strategy_v2.infrastructure.backtest_run_repository import (
    BacktestRunConflict, BacktestRunRepository,
)


def test_run_lifecycle_is_persisted_and_events_are_append_only(tmp_path):
    path = str(tmp_path / "runs.db")
    repository = BacktestRunRepository(path)
    created = repository.create_run(
        run_id="run-1", snapshot_id="snapshot-1", suite_hash="suite-hash",
        request={"code": "123001", "timeframe": "5m", "starting_cash": 100000},
    )
    assert created["status"] == "created"
    running = repository.transition("run-1", "running", account_id="account-1")
    assert running["status"] == "running"
    completed = repository.transition(
        "run-1", "completed", report_id="report-1",
        result={"sample_count": 120, "ledger_balanced": True},
    )
    assert completed["status"] == "completed"
    assert completed["account_id"] == "account-1"
    assert completed["report_id"] == "report-1"
    assert completed["result"]["ledger_balanced"] is True
    assert repository.list_runs("snapshot-1")[0]["run_id"] == "run-1"
    assert [item["event_type"] for item in repository.list_events("run-1")] == [
        "RUN_CREATED", "RUN_RUNNING", "RUN_COMPLETED",
    ]
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM strategy_backtest_run_events")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("UPDATE strategy_backtest_run_events SET event_type='tampered'")


def test_run_id_cannot_be_reused_or_transitioned_after_terminal_state(tmp_path):
    repository = BacktestRunRepository(str(tmp_path / "runs.db"))
    repository.create_run(
        run_id="run-1", snapshot_id="snapshot-1", suite_hash="suite-hash",
        request={"code": "123001"},
    )
    with pytest.raises(BacktestRunConflict, match="已存在"):
        repository.create_run(
            run_id="run-1", snapshot_id="snapshot-1", suite_hash="suite-hash",
            request={"code": "123001"},
        )
    with pytest.raises(BacktestRunConflict, match="不同回测请求"):
        repository.create_run(
            run_id="run-1", snapshot_id="snapshot-1", suite_hash="suite-hash",
            request={"code": "123002"},
        )
    repository.transition("run-1", "running")
    repository.transition("run-1", "failed", error_code="TEST", error_message="failed")
    with pytest.raises(BacktestRunConflict, match="非法状态迁移"):
        repository.transition("run-1", "running")
