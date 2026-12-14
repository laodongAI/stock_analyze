from __future__ import annotations

import sqlite3

import pytest

from backend.strategy_v2.infrastructure.review_parity_repository import (
    ReviewParityError, ReviewParityRepository,
)


def _report():
    return {
        "status": "diverged", "same_input": True,
        "input_fingerprint": {
            "market_snapshot_hash": "market",
            "strategy_parameters_hash": "params",
            "trade_input_hash": "trades",
            "event_input_hash": "events",
        },
        "metrics": {
            "losses": {"equal": True, "difference_count": 0, "differences": [], "differences_truncated": False},
            "missed_buys": {"equal": False, "difference_count": 1, "differences": [
                {"path": "$.items[episode_id=x].reason", "kind": "value", "v1": "A", "v2": "B"},
            ], "differences_truncated": False},
            "missed_sells": {"equal": True, "difference_count": 0, "differences": [], "differences_truncated": False},
        },
    }


def test_parity_report_is_immutable_and_unexplained_differences_cannot_be_accepted(tmp_path):
    path = str(tmp_path / "parity.db")
    repository = ReviewParityRepository(path)
    saved = repository.save_report(_report(), run_id="run-1", snapshot_id="snapshot-1")
    report_id = saved["parity_report_id"]
    with pytest.raises(ReviewParityError, match="未解释差异"):
        repository.assess(report_id, reviewer="reviewer", explanations=[], accept=True)
    assessment = repository.assess(
        report_id, reviewer="reviewer",
        explanations=[{
            "metric": "missed_buys", "path": "$.items[episode_id=x].reason",
            "explanation": "V1 与 V2 对该 episode 的原因编码不同，按原始阻断事件逐条核验后确认",
            "evidence_ref": "local-evidence://run-1/episode-x",
        }],
        accept=False,
    )
    assert assessment["accepted"] is False
    assert repository.get_report(report_id)["migration_accepted"] is False
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE strategy_review_parity_reports SET report_hash='bad'")


def test_parity_repository_rejects_missing_fingerprints_or_metrics(tmp_path):
    repository = ReviewParityRepository(str(tmp_path / "parity.db"))
    report = _report()
    report["input_fingerprint"].pop("event_input_hash")
    with pytest.raises(ReviewParityError, match="fingerprints"):
        repository.save_report(report)
    report = _report()
    report["metrics"].pop("missed_sells")
    with pytest.raises(ReviewParityError, match="three"):
        repository.save_report(report)


def test_equal_parity_can_only_be_accepted_with_complete_evidence_backed_assessment(tmp_path):
    repository = ReviewParityRepository(str(tmp_path / "parity.db"))
    report = _report()
    report["status"] = "parity"
    report["metrics"]["missed_buys"] = {
        "equal": True, "difference_count": 0, "differences": [], "differences_truncated": False,
    }
    saved = repository.save_report(report)
    assessment = repository.assess(
        saved["parity_report_id"], reviewer="reviewer", explanations=[], accept=True,
    )
    assert assessment["accepted"] is True
    assert repository.get_report(saved["parity_report_id"])["migration_accepted"] is True
