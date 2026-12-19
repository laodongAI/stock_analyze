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


def test_decision_evidence_is_snapshot_bound_hashed_and_append_only(tmp_path):
    path = str(tmp_path / "runs-evidence.db")
    repository = BacktestRunRepository(path)
    repository.create_run(
        run_id="run-evidence", snapshot_id="snapshot-1", suite_hash="suite-hash",
        request={"symbol": "123001", "timeframe": "5m"},
    )
    repository.transition("run-evidence", "running")
    payload = {
        "feature_snapshot": {"macd_hist": 0.12, "__meta__": {"source_revision": "rev-1"}},
        "decision": {"signal": "BUY", "reason_code": "BUY_RULE_MATCH"},
    }
    saved = repository.append_decision_evidence(
        run_id="run-evidence", snapshot_id="snapshot-1", symbol="123001",
        timeframe="5m", bar_timestamp="2026-04-01T10:00:00+00:00", payload=payload,
    )
    assert saved["payload_hash"]
    listed = repository.list_decision_evidence("run-evidence")
    assert len(listed) == 1
    assert listed[0]["payload"] == payload
    same = repository.append_decision_evidence(
        run_id="run-evidence", snapshot_id="snapshot-1", symbol="123001",
        timeframe="5m", bar_timestamp="2026-04-01T10:00:00+00:00", payload=payload,
    )
    assert same["evidence_id"] == saved["evidence_id"]
    with pytest.raises(BacktestRunConflict, match="不可变证据"):
        repository.append_decision_evidence(
            run_id="run-evidence", snapshot_id="snapshot-1", symbol="123001",
            timeframe="5m", bar_timestamp="2026-04-01T10:00:00+00:00",
            payload={"decision": {"signal": "SELL"}},
        )
    with pytest.raises(Exception, match="snapshot"):
        repository.append_decision_evidence(
            run_id="run-evidence", snapshot_id="wrong-snapshot", symbol="123001",
            timeframe="5m", bar_timestamp="2026-04-01T10:05:00+00:00", payload=payload,
        )
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("DELETE FROM strategy_backtest_decision_evidence")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE strategy_backtest_decision_evidence SET payload_json='{}'")
    event_types = [item["event_type"] for item in repository.list_events("run-evidence")]
    assert event_types == [
        "RUN_CREATED", "RUN_RUNNING", "DECISION_EVIDENCE_RECORDED",
        "DECISION_EVALUATED", "MONITOR_POOL_MEMBERSHIP_OBSERVED",
    ]


def test_equal_recording_times_preserve_append_order(tmp_path):
    repository = BacktestRunRepository(str(tmp_path / "runs.db"))
    with sqlite3.connect(tmp_path / "runs.db") as db:
        for event_id, kind in [("z", "DECISION_EVIDENCE_RECORDED"), ("a", "DECISION_EVALUATED")]:
            db.execute("INSERT INTO strategy_backtest_run_events VALUES (?, ?, ?, ?, ?)",
                       (event_id, "run-1", kind, "{}", "2026-04-01T00:00:00+00:00"))
    assert [row["event_id"] for row in repository.list_events("run-1")] == ["z", "a"]
