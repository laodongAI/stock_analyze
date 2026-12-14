from __future__ import annotations

import pytest

from backend.strategy_v2.api.router import create_strategy_asset, create_strategy_version
from backend.strategy_v2.application.risk_review import RiskReviewService
from backend.strategy_v2.infrastructure.suite_repository import (
    SQLiteSuiteRepository, SuiteApprovalError,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def _node(feature: str, operator: str, value):
    return {"type": "operator", "op": operator, "args": [
        {"type": "feature", "key": feature}, {"type": "literal", "value": value},
    ]}


def _assets(tmp_path, monkeypatch, stop_loss_pct=1.5):
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", str(tmp_path / "strategy-v2.db"))
    expressions = {
        "selection": _node("bond_rating", "EQ", "AA"),
        "buy": _node("macd_hist", "GT", 0),
        "sell": _node("macd_hist", "LT", 0),
        "risk": {"type": "operator", "op": "AND", "args": [
            _node("is_suspended", "EQ", False),
            _node("is_redeem_risk", "EQ", False),
            _node("bond_amount", "GT", 1000000),
            _node("remaining_years", "GT", 0.5),
        ]},
    }
    result = {}
    for kind, expression in expressions.items():
        metadata = {"validation": {"valid": True}}
        if kind == "selection":
            metadata["selection_config"] = {"target_count": 10}
        if kind == "risk":
            metadata["risk_policy"] = {
                "max_trade_loss_pct": 2,
                "stop_loss_pct": stop_loss_pct,
                "max_single_bond_position_pct": 20,
                "max_total_position_pct": 70,
                "max_portfolio_drawdown_pct": 8,
            }
        created = create_strategy_asset({
            "name": f"test-{kind}", "strategy_type": kind,
            "expression": expression, "metadata": metadata,
        })
        result[kind] = {
            "asset_id": created["version"]["asset_id"],
            "version": 1,
            "content_hash": created["version"]["content_hash"],
        }
    return result


def test_suite_requires_exact_four_versioned_bindings_and_freezes_snapshot(tmp_path, monkeypatch) -> None:
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("test suite", bindings)
    assert suite["version"] == 1
    assert suite["bindings"] == bindings
    next_version = create_strategy_version(bindings["buy"]["asset_id"], {
        "expression": _node("macd_hist", "GT", 0.1),
        "metadata": {"validation": {"valid": True}},
    })["version"]
    next_bindings = {**bindings, "buy": {
        "asset_id": bindings["buy"]["asset_id"], "version": next_version["version"],
        "content_hash": next_version["content_hash"],
    }}
    second = repo.create_version(suite["suite_id"], next_bindings)
    assert second["version"] == 2


def test_suite_rejects_missing_or_wrong_type_binding(tmp_path, monkeypatch) -> None:
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    with pytest.raises(ValueError, match="四类"):
        repo.create_suite("incomplete", {key: value for key, value in bindings.items() if key != "risk"})
    wrong = dict(bindings)
    wrong["risk"] = bindings["buy"]
    with pytest.raises(ValueError, match="错误类型"):
        repo.create_suite("wrong type", wrong)


def test_risk_review_is_real_and_blocks_without_verified_backtest(tmp_path, monkeypatch) -> None:
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("review suite", bindings)
    report = RiskReviewService(repo).review(suite["suite_id"], 1)
    assert report["status"] == "blocked"
    assert "BACKTEST_EVIDENCE" in report["blockers"]
    with pytest.raises(SuiteApprovalError, match="未通过"):
        repo.approve(suite["suite_id"], 1, report["report_id"], "unit-test")


def test_snapshot_cannot_be_created_without_approval(tmp_path, monkeypatch) -> None:
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("snapshot suite", bindings)
    with pytest.raises(SuiteApprovalError, match="有效审批"):
        repo.create_snapshot(suite["suite_id"], 1, "missing-approval")


def test_risk_review_rejects_stop_loss_above_trade_loss_limit(tmp_path, monkeypatch):
    bindings = _assets(tmp_path, monkeypatch, stop_loss_pct=2.5)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("invalid stop suite", bindings)
    report = RiskReviewService(repo).review(suite["suite_id"], 1)
    assert report["status"] == "blocked"
    assert "RISK_STOP_LOSS_WITHIN_TRADE_LIMIT" in report["blockers"]


def test_risk_review_rejects_holdout_window_before_suite_freeze(tmp_path, monkeypatch):
    monkeypatch.setattr(
        SQLiteStrategyRepository, "_now",
        staticmethod(lambda: "2026-02-28T00:00:00+00:00"),
    )
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("freeze validation suite", bindings)
    frozen_at = repo.get_version(suite["suite_id"], 1)["created_at"]
    report_loader = lambda report_id: {
        "status": "passed", "suite_hash": suite["content_hash"],
        "out_of_sample": True, "window_type": "out_of_sample",
        "suite_version_created_at": frozen_at,
        "out_of_sample_start": "2026-01-01T00:00:00+00:00",
        "window_start": "2026-01-01T00:00:00+00:00",
        "window_end": "2026-01-02T00:00:00+00:00",
        "sample_count": 120, "report_hash": "e" * 64,
        "metrics": {"ledger_balanced": True, "max_drawdown_pct": 1, "max_trade_loss_pct": 1},
        "execution_model": {"fill_rule": "next_executable_bar_only"},
    }
    report = RiskReviewService(repo, report_loader).review(
        suite["suite_id"], 1, backtest_report_id="before-freeze",
    )
    assert report["status"] == "blocked"
    assert "BACKTEST_OOS_AFTER_FREEZE" in report["blockers"]


def test_repository_refuses_approval_without_freeze_time_holdout_check(tmp_path, monkeypatch):
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("missing holdout suite", bindings)
    report = repo.save_risk_report(suite["suite_id"], 1, {
        "status": "passed", "suite_hash": suite["content_hash"], "checks": [],
    })
    with pytest.raises(SuiteApprovalError, match="样本外证据"):
        repo.approve(suite["suite_id"], 1, report["report_id"], "unit-test")


def test_risk_review_rejects_oos_report_without_point_in_time_data_provenance(tmp_path, monkeypatch):
    monkeypatch.setattr(
        SQLiteStrategyRepository, "_now",
        staticmethod(lambda: "2026-02-28T00:00:00+00:00"),
    )
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("missing provenance suite", bindings)
    frozen_at = repo.get_version(suite["suite_id"], 1)["created_at"]
    report_loader = lambda report_id: {
        "status": "passed", "suite_hash": suite["content_hash"],
        "out_of_sample": True, "window_type": "out_of_sample",
        "suite_version_created_at": frozen_at,
        "out_of_sample_start": "2026-04-01T00:00:00+00:00",
        "window_start": "2026-04-01T00:00:00+00:00",
        "window_end": "2026-04-02T00:00:00+00:00",
        "sample_count": 120, "report_hash": "f" * 64,
        "metrics": {"ledger_balanced": True, "max_drawdown_pct": 1, "max_trade_loss_pct": 1},
        "execution_model": {"fill_rule": "next_executable_bar_only"},
    }
    report = RiskReviewService(repo, report_loader).review(
        suite["suite_id"], 1, backtest_report_id="missing-provenance",
    )
    assert report["status"] == "blocked"
    assert "BACKTEST_POINT_IN_TIME_PROVENANCE" in report["blockers"]
    assert "BACKTEST_DATA_PREFLIGHT_READY" in report["blockers"]


def test_research_snapshot_creation_is_idempotent_for_same_immutable_version(tmp_path, monkeypatch):
    bindings = _assets(tmp_path, monkeypatch)
    repo = SQLiteSuiteRepository()
    suite = repo.create_suite("idempotent research suite", bindings)

    first = repo.create_research_snapshot(suite["suite_id"], 1)
    second = repo.create_research_snapshot(suite["suite_id"], 1)

    assert second["snapshot_id"] == first["snapshot_id"]
    assert second["snapshot_hash"] == first["snapshot_hash"]
    assert second["created_at"] == first["created_at"]
    assert repo.get_snapshot(first["snapshot_id"])["snapshot_type"] == "research"
    events = [event for event in repo.list_events(suite["suite_id"])
              if event["event_type"] == "SUITE_RESEARCH_SNAPSHOT_CREATED"]
    assert len(events) == 1
