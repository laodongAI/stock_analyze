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

    # Arbitrary non-empty IDs are not evidence: they must resolve to
    # persisted, content-addressed report records for this exact strategy version.
    with pytest.raises(ValueError, match="审批证据不存在"):
        repo.transition_lifecycle(
            "trade.swing", 1, StrategyLifecycle.APPROVED, "approver", "伪造证据",
            {"backtest_report_id": "bt-001", "paper_report_id": "paper-001",
             "risk_review_id": "risk-001"},
        )
    for evidence_id, kind in (("bt-001", "backtest"), ("paper-001", "paper"),
                              ("risk-001", "risk_review")):
        repo.register_validation_evidence(
            evidence_id, "trade.swing", 1, kind, "test_report", evidence_id,
            {"report_id": evidence_id, "passed": True, "metrics": {"sample": 20}},
        )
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



def _typed_version(strategy_id, kind, number=1):
    return StrategyVersion(
        strategy_id=strategy_id, version=number, kind=kind,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition={"name": strategy_id, "revision": number},
        parent_version=number - 1 if number > 1 else None,
    )


def test_combination_pins_existing_selection_and_trading_versions(memory_store):
    from stock_analysis.strategy_domain import StrategyCombination

    repo.create_version(_typed_version("select.momentum", StrategyKind.SELECTION),
                         "动量选债", actor="tester")
    repo.create_version(_typed_version("trade.rebound", StrategyKind.TRADING),
                         "超跌反弹", actor="tester")
    combination = StrategyCombination(
        strategy_id="combo.daily",
        name="每日选债+波段交易",
        selection_strategy_id="select.momentum",
        selection_version=1,
        trading_strategy_id="trade.rebound",
        trading_version=1,
        execution={"max_positions": 10},
        account={"initial_cash": 100000},
    )

    saved = repo.create_combination_version(combination, 1, actor="tester")

    assert saved["kind"] == "combination"
    assert saved["snapshot"]["definition"] == {
        "selection_strategy_id": "select.momentum",
        "selection_version": 1,
        "trading_strategy_id": "trade.rebound",
        "trading_version": 1,
        "execution": {"max_positions": 10},
        "account": {"initial_cash": 100000},
    }


def test_combination_rejects_missing_or_wrong_kind_references(memory_store):
    from stock_analysis.strategy_domain import StrategyCombination

    repo.create_version(_typed_version("trade.only", StrategyKind.TRADING),
                        "交易策略", actor="tester")
    missing = StrategyCombination(
        strategy_id="combo.missing", name="引用缺失",
        selection_strategy_id="select.missing", selection_version=1,
        trading_strategy_id="trade.only", trading_version=1,
    )
    with pytest.raises(ValueError, match="选股策略版本不存在"):
        repo.create_combination_version(missing, 1, actor="tester")
    assert repo.get_version("combo.missing") is None

    wrong_kind = StrategyCombination(
        strategy_id="combo.wrong", name="类型错误",
        selection_strategy_id="trade.only", selection_version=1,
        trading_strategy_id="trade.only", trading_version=1,
    )
    with pytest.raises(ValueError, match="选股策略类型错误"):
        repo.create_combination_version(wrong_kind, 1, actor="tester")
    assert repo.get_version("combo.wrong") is None


def test_combination_reference_is_pinned_to_exact_version(memory_store):
    from stock_analysis.strategy_domain import StrategyCombination

    repo.create_version(_typed_version("select.versioned", StrategyKind.SELECTION),
                        "选股v1", actor="tester")
    repo.create_version(_typed_version("trade.versioned", StrategyKind.TRADING),
                        "交易v1", actor="tester")
    combination = StrategyCombination(
        strategy_id="combo.pinned", name="固定版本组合",
        selection_strategy_id="select.versioned", selection_version=2,
        trading_strategy_id="trade.versioned", trading_version=1,
    )
    with pytest.raises(ValueError, match="选股策略版本不存在"):
        repo.create_combination_version(combination, 1, actor="tester")



def test_list_latest_definitions_returns_latest_version_and_current_lifecycle(memory_store):
    first = _version(number=1)
    repo.create_version(first, "波段v1", actor="tester")
    second = _version(number=2, parent=1,
                      definition={"entry": {"macd": "bull"}, "risk": {"stop": 0.015}})
    repo.create_version(second, "波段v2", actor="tester")
    repo.transition_lifecycle("trade.swing", 2, StrategyLifecycle.RESEARCH,
                              "reviewer", "进入研究")

    rows = repo.list_latest_definitions()

    assert len(rows) == 1
    assert rows[0]["strategy_id"] == "trade.swing"
    assert rows[0]["version"] == 2
    assert rows[0]["lifecycle"] == "research"
    assert rows[0]["snapshot"]["definition"]["risk"]["stop"] == 0.015


def test_lifecycle_projection_audit_matches_event_chain(memory_store):
    repo.create_version(_version(), "波段", actor="tester")
    repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.RESEARCH,
                              "reviewer", "开始研究")
    audit = repo.audit_lifecycle_projection("trade.swing", 1)
    assert audit["consistent"] is True
    assert audit["projected_status"] == "research"
    assert audit["event_count"] == 2


def test_evidence_is_bound_to_exact_strategy_version_and_kind(memory_store):
    repo.create_version(_version(), "波段", actor="tester")
    evidence = repo.register_validation_evidence(
        "bt-real", "trade.swing", 1, "backtest", "backtest_run", "run-001",
        {"run_id": "run-001", "metrics": {"trades": 25}},
    )
    assert evidence["content_digest"]
    with pytest.raises(ValueError, match="证据关联的策略版本不存在"):
        repo.register_validation_evidence(
            "bt-other", "trade.swing", 2, "backtest", "backtest_run", "run-002",
            {"run_id": "run-002"},
        )
    with pytest.raises(ValueError, match="不支持的审批证据类型"):
        repo.register_validation_evidence(
            "bad-kind", "trade.swing", 1, "other", "report", "r1", {"x": 1},
        )


def test_paper_run_instance_pins_combination_and_owns_separate_account(memory_store):
    from stock_analysis.strategy_domain import StrategyCombination

    repo.create_version(_typed_version("select.run", StrategyKind.SELECTION), "选股", actor="tester")
    repo.create_version(_typed_version("trade.run", StrategyKind.TRADING), "交易", actor="tester")
    for strategy_id in ("select.run", "trade.run"):
        repo.transition_lifecycle(strategy_id, 1, StrategyLifecycle.BACKTEST_VALIDATED,
                                  "validator", "回测验证通过")
    combo = StrategyCombination(
        strategy_id="combo.run", name="运行组合",
        selection_strategy_id="select.run", selection_version=1,
        trading_strategy_id="trade.run", trading_version=1,
        account={"initial_cash": 50000},
    )
    repo.create_combination_version(combo, 1, actor="tester")
    repo.transition_lifecycle("combo.run", 1, StrategyLifecycle.RESEARCH, "researcher", "研究")
    repo.transition_lifecycle("combo.run", 1, StrategyLifecycle.BACKTEST_VALIDATED, "validator", "组合回测")
    repo.transition_lifecycle("combo.run", 1, StrategyLifecycle.PAPER_VALIDATING, "operator", "进入模拟验证")

    first = repo.create_paper_run_instance("combo.run", 1, 100000, "tester")
    second = repo.create_paper_run_instance("combo.run", 1, 200000, "tester")

    assert first["state"] == "configured"
    assert first["execution_connected"] is False
    assert first["combination_version"] == 1
    assert first["account_id"] != second["account_id"]
    instances = repo.list_paper_run_instances("combo.run")
    assert len(instances) == 2
    assert {item["initial_cash"] for item in instances} == {100000, 200000}


def test_paper_run_instance_rejects_unvalidated_combination(memory_store):
    from stock_analysis.strategy_domain import StrategyCombination

    repo.create_version(_typed_version("select.notready", StrategyKind.SELECTION), "选股", actor="tester")
    repo.create_version(_typed_version("trade.notready", StrategyKind.TRADING), "交易", actor="tester")
    combo = StrategyCombination(
        strategy_id="combo.notready", name="未验证组合",
        selection_strategy_id="select.notready", selection_version=1,
        trading_strategy_id="trade.notready", trading_version=1,
    )
    repo.create_combination_version(combo, 1, actor="tester")
    with pytest.raises(ValueError, match="模拟验证或已批准"):
        repo.create_paper_run_instance("combo.notready", 1, 100000)
