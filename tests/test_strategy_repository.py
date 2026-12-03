from __future__ import annotations

import sqlite3

import pytest

from stock_analysis import strategy_repository as repo
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion


@pytest.fixture
def memory_store(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(repo.store, "connect", lambda: conn)
    yield conn
    conn.close()


def _version(number=1, lifecycle=StrategyLifecycle.DRAFT, parent=None, definition=None):
    return StrategyVersion(
        strategy_id="trade.swing",
        version=number,
        kind=StrategyKind.TRADING,
        lifecycle=lifecycle,
        definition=definition or {"entry": {"macd": "bull"}, "risk": {"stop": 0.02}},
        parent_version=parent,
    )


def test_create_and_read_immutable_strategy_version(memory_store):
    created = repo.create_version(_version(), "15分钟波段", "测试策略", actor="tester")
    assert created["strategy_id"] == "trade.swing"
    assert created["version"] == 1
    assert created["lifecycle"] == "draft"
    assert len(created["digest"]) == 64

    fetched = repo.get_version("trade.swing")
    assert fetched["snapshot"]["definition"]["risk"]["stop"] == 0.02
    assert repo.list_versions("trade.swing")[0]["digest"] == created["digest"]


def test_versions_are_append_only_and_require_monotonic_version(memory_store):
    repo.create_version(_version(), "波段", actor="tester")
    with pytest.raises(ValueError, match="版本号冲突"):
        repo.create_version(_version(number=3, parent=1), "错误版本", actor="tester")

    second = repo.create_version(
        _version(number=2, parent=1, definition={"entry": {"macd": "bull"}, "risk": {"stop": 0.015}}),
        "波段", actor="tester",
    )
    assert second["version"] == 2
    assert len(repo.list_versions("trade.swing")) == 2


def test_strategy_id_cannot_change_kind(memory_store):
    repo.create_version(_version(), "波段", actor="tester")
    changed_kind = StrategyVersion(
        strategy_id="trade.swing", version=2, kind=StrategyKind.SELECTION,
        lifecycle=StrategyLifecycle.DRAFT, definition={"target_count": 10},
        parent_version=1,
    )
    with pytest.raises(ValueError, match="不能改变策略类型"):
        repo.create_version(changed_kind, "误用", actor="tester")


def test_lifecycle_transition_requires_evidence_for_approval(memory_store):
    repo.create_version(_version(), "波段", actor="tester")
    repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.RESEARCH,
                              "reviewer", "开始研究")
    repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.BACKTEST_VALIDATED,
                              "validator", "回测通过",
                              {"backtest_report_id": "bt-001"})
    repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.PAPER_VALIDATING,
                              "operator", "开始模拟验证")
    repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.PENDING_APPROVAL,
                              "reviewer", "模拟验证完成",
                              {"paper_report_id": "paper-001"})
    with pytest.raises(ValueError, match="批准缺少验证证据"):
        repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.APPROVED,
                                  "approver", "批准", {"paper_report_id": "paper-001"})

    approved = repo.transition_lifecycle(
        "trade.swing", 1, StrategyLifecycle.APPROVED, "approver", "证据齐备",
        {"backtest_report_id": "bt-001", "paper_report_id": "paper-001",
         "risk_review_id": "risk-001"},
    )
    assert approved["lifecycle"] == "approved"
    events = repo.list_lifecycle_events("trade.swing", 1)
    assert [event["to_status"] for event in events] == [
        "draft", "research", "backtest_validated", "paper_validating",
        "pending_approval", "approved",
    ]
    # Digest remains the same when lifecycle projection changes.
    assert approved["digest"] == repo.get_version("trade.swing", 1)["digest"]
    assert approved["snapshot"]["lifecycle"] == "draft"


def test_invalid_lifecycle_jump_is_rejected(memory_store):
    repo.create_version(_version(), "波段", actor="tester")
    with pytest.raises(ValueError, match="不允许的生命周期迁移"):
        repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.APPROVED,
                                  "approver", "越级审批",
                                  {"backtest_report_id": "b", "paper_report_id": "p",
                                   "risk_review_id": "r"})
