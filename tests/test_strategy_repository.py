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


def _seed_ready_selection_pool(conn, combination_id, selection_strategy_id, selection_version=1):
    from stock_analysis import strategy_selection

    strategy_selection.ensure_schema()
    run_id = "selection-run-" + combination_id
    # 2026-12-12 适配（根因）：create_paper_run_instance 新增摘要一致性校验
    # （strategy_repository.py:962-964）：选债快照 strategy_combo_selection_run.rule_version
    # 必须等于组合绑定选债策略版本在 strategy_definition_version 中的 digest
    # （生产写入方 strategy_selection.py:277 即 rule_version = asset["digest"]）。
    # 旧 fixture 写死 "test-rules" 会触发「选债快照规则摘要与组合绑定的选债策略版本不一致」。
    # 此处改为读取该选债策略版本的真实 digest，与生产契约保持一致。
    selection_digest = repo.get_version(selection_strategy_id, selection_version)["digest"]
    conn.execute(
        """INSERT INTO strategy_combo_selection_run
           (run_id,combination_id,combination_version,selection_strategy_id,selection_version,
            as_of,rule_version,market_state,candidate_count,excluded_count,selected_count,state,reason,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (run_id, combination_id, 1, selection_strategy_id, selection_version,
         "2026-12-08T09:45:00+08:00", selection_digest, "range", 10, 0, 10, "ready", "",
         "2026-12-08T09:45:00+08:00"),
    )
    conn.executemany(
        """INSERT INTO strategy_combo_selection_item
           (run_id,code,name,rank_order,selected,score,score_parts_json,reasons_json,snapshot_json)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        [(run_id, f"110{i:03d}", f"测试转债{i}", i, 1, 90-i, "{}", "[]", "{}")
         for i in range(1, 11)],
    )
    return run_id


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
    # 2026-12-08 适配：实现统一了缺证据报错文案为「生命周期变更缺少验证证据：<字段>」
    # （APPROVED 需 backtest/paper/risk_review 三件齐备，此处只传 paper → 报缺 backtest）。
    with pytest.raises(ValueError, match="生命周期变更缺少验证证据"):
        repo.transition_lifecycle("trade.swing", 1, StrategyLifecycle.APPROVED,
                                  "approver", "批准", {"paper_report_id": "paper-001"})

    # Arbitrary non-empty IDs are not evidence: they must resolve to
    # persisted, content-addressed report records for this exact strategy version.
    # 2026-12-08 适配：实现报错文案统一为「验证证据不存在或不属于当前策略版本」。
    with pytest.raises(ValueError, match="验证证据不存在或不属于当前策略版本"):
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
    assert first["ledger_ready"] is True
    assert first["execution_connected"] is False
    from stock_analysis import strategy_run_ledger
    assert strategy_run_ledger.get_account(first["run_id"])["initial_cash"] == 100000
    assert strategy_run_ledger.get_account(second["run_id"])["initial_cash"] == 200000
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


def _four_part_asset(strategy_id, kind):
    return StrategyVersion(
        strategy_id=strategy_id, version=1, kind=kind,
        lifecycle=StrategyLifecycle.BACKTEST_VALIDATED,
        definition={"legacy_source": "test_fixture", "rules": {"enabled": True}},
    )


def test_four_part_combination_pins_all_typed_versions_and_rejects_wrong_kind(memory_store):
    refs = {
        "selection": ("asset.selection", StrategyKind.SELECTION),
        "buy": ("asset.buy", StrategyKind.BUY),
        "sell": ("asset.sell", StrategyKind.SELL),
        "risk": ("asset.risk", StrategyKind.RISK),
    }
    for _, (strategy_id, kind) in refs.items():
        repo.create_version(_four_part_asset(strategy_id, kind), strategy_id, actor="tester")
    saved = repo.create_four_part_combination_version(
        "combo.four", "四策略组合", "完整四类引用", 1,
        {key: {"strategy_id": value[0], "version": 1} for key, value in refs.items()},
        {"initial_cash": 100000, "max_single_position_pct": 15,
         "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
         "max_drawdown_pct": 8},
        actor="tester", reason="four-part test",
    )
    definition = saved["snapshot"]["definition"]
    assert set(definition["refs"]) == {"selection", "buy", "sell", "risk"}
    assert definition["buy_strategy_id"] == "asset.buy"
    assert definition["sell_strategy_id"] == "asset.sell"
    assert definition["risk_strategy_id"] == "asset.risk"
    assert len(saved["digest"]) == 64

    bad_refs = dict(definition["refs"])
    bad_refs["risk"] = {"strategy_id": "asset.buy", "version": 1}
    with pytest.raises(ValueError, match="风控策略类型错误"):
        repo.create_four_part_combination_version(
            "combo.wrong-four", "错误引用", "", 1, bad_refs,
            {"initial_cash": 100000}, actor="tester",
        )
    assert repo.get_version("combo.wrong-four") is None


def test_four_part_combination_version_append_is_immutable(memory_store):
    kinds = {
        "selection": StrategyKind.SELECTION, "buy": StrategyKind.BUY,
        "sell": StrategyKind.SELL, "risk": StrategyKind.RISK,
    }
    refs = {}
    for key, kind in kinds.items():
        strategy_id = "versioned." + key
        repo.create_version(_four_part_asset(strategy_id, kind), key, actor="tester")
        refs[key] = {"strategy_id": strategy_id, "version": 1}
    account = {"initial_cash": 100000, "max_single_position_pct": 15,
               "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
               "max_drawdown_pct": 8}
    first = repo.create_four_part_combination_version(
        "combo.versioned", "版本组合", "", 1, refs, account, actor="tester")
    second = repo.create_four_part_combination_version(
        "combo.versioned", "版本组合", "", 2, refs, account,
        parent_version=1, actor="tester", reason="no-op copy",
    )
    assert first["digest"] == repo.get_version("combo.versioned", 1)["digest"]
    assert second["version"] == 2
    assert second["snapshot"]["parent_version"] == 1



def test_four_part_adapter_rejects_unmapped_custom_rule_definitions(memory_store):
    from stock_analysis import strategy_combo_adapter
    from stock_analysis.strategy_domain import StrategyKind

    kinds = {
        "selection": StrategyKind.SELECTION, "buy": StrategyKind.BUY,
        "sell": StrategyKind.SELL, "risk": StrategyKind.RISK,
    }
    refs = {}
    for key, kind in kinds.items():
        strategy_id = "adapter." + key
        repo.create_version(
            StrategyVersion(strategy_id=strategy_id, version=1, kind=kind,
                            lifecycle=StrategyLifecycle.BACKTEST_VALIDATED,
                            definition={"custom_rule_payload": {"enabled": True}}),
            key, actor="tester",
        )
        refs[key] = {"strategy_id": strategy_id, "version": 1}
    repo.create_four_part_combination_version(
        "combo.adapter", "适配器测试", "", 1, refs,
        {"initial_cash": 100000, "max_single_position_pct": 15,
         "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
         "max_drawdown_pct": 8}, actor="tester",
    )
    # Isolate the compiler contract: the lifecycle was advanced by the repository's
    # separately tested evidence workflow; this test focuses on lossless mapping.
    memory_store.execute(
        "UPDATE strategy_definition_version SET lifecycle=? WHERE strategy_id=? AND version=1",
        (StrategyLifecycle.PAPER_VALIDATING.value, "combo.adapter"),
    )
    with pytest.raises(ValueError, match="仅支持同一旧策略集迁移生成"):
        strategy_combo_adapter.compile_four_part_combination("combo.adapter", 1)

def test_four_part_paper_run_requires_all_four_validated_assets(memory_store):
    kinds = {
        "selection": StrategyKind.SELECTION, "buy": StrategyKind.BUY,
        "sell": StrategyKind.SELL, "risk": StrategyKind.RISK,
    }
    refs = {}
    for key, kind in kinds.items():
        strategy_id = "paper." + key
        repo.create_version(
            StrategyVersion(strategy_id=strategy_id, version=1, kind=kind,
                            lifecycle=StrategyLifecycle.RESEARCH,
                            definition={"legacy_source": "test", "kind": key}),
            key, actor="tester",
        )
        refs[key] = {"strategy_id": strategy_id, "version": 1}
    combo = repo.create_four_part_combination_version(
        "combo.paper-four", "四策略模拟组合", "", 1, refs,
        {"initial_cash": 100000}, actor="tester",
    )
    repo.transition_lifecycle("combo.paper-four", 1, StrategyLifecycle.RESEARCH, "tester", "research")
    repo.register_validation_evidence(
        "combo-four-bt", "combo.paper-four", 1, "backtest", "test_backtest",
        "combo-four-run", {"run_id": "combo-four-run", "passed": True},
    )
    backtest_evidence = {"backtest_report_id": "combo-four-bt"}
    repo.transition_lifecycle("combo.paper-four", 1, StrategyLifecycle.BACKTEST_VALIDATED,
                              "tester", "backtest", backtest_evidence)
    repo.transition_lifecycle("combo.paper-four", 1, StrategyLifecycle.PAPER_VALIDATING,
                              "tester", "paper", backtest_evidence)
    with pytest.raises(ValueError, match="尚无选债池快照"):
        repo.create_paper_run_instance("combo.paper-four", 1, 100000, "tester")

    selection_run_id = _seed_ready_selection_pool(
        memory_store, "combo.paper-four", refs["selection"]["strategy_id"])
    run = repo.create_paper_run_instance("combo.paper-four", 1, 100000, "tester")
    assert run["combination_version"] == 1
    assert run["selection_run_id"] == selection_run_id
    assert run["execution_connected"] is False
    assert run["state"] == "configured"
    listed = repo.list_paper_run_instances("combo.paper-four")
    assert listed[0]["selection_run_id"] == selection_run_id

    memory_store.execute(
        "UPDATE strategy_combo_selection_run SET selected_count=9 WHERE run_id=?",
        (selection_run_id,),
    )
    with pytest.raises(ValueError, match="未达到10只有效标的"):
        repo.create_paper_run_instance("combo.paper-four", 1, 100000, "tester")


def test_legacy_strategy_set_migration_creates_four_typed_assets_idempotently(memory_store, monkeypatch):
    from stock_analysis import strategy_migration, strategy_set_presets

    monkeypatch.setattr(strategy_set_presets, "PRESETS", strategy_set_presets.PRESETS[:2])
    first = strategy_migration.migrate_strategy_set_presets()
    second = strategy_migration.migrate_strategy_set_presets()
    assert first["total"] == 8
    assert first["created"] == 8
    assert second["created"] == 0
    assert second["total"] == 8
    assert first["approval_granted"] is False
    assert first["paper_enabled"] is False
    rows = repo.list_latest_definitions()
    assert len(rows) == 8
    assert {row["kind"] for row in rows} == {"selection", "buy", "sell", "risk"}
    assert all(row["lifecycle"] == "research" for row in rows)
    selection = next(row for row in rows if row["kind"] == "selection")
    assert selection["snapshot"]["definition"]["target_count"] == 10


def test_four_part_lifecycle_requires_scoped_backtest_paper_and_risk_evidence(memory_store):
    kinds = {
        "selection": StrategyKind.SELECTION, "buy": StrategyKind.BUY,
        "sell": StrategyKind.SELL, "risk": StrategyKind.RISK,
    }
    refs = {}
    for key, kind in kinds.items():
        strategy_id = "gate." + key
        repo.create_version(_four_part_asset(strategy_id, kind), key, actor="tester")
        refs[key] = {"strategy_id": strategy_id, "version": 1}
    repo.create_four_part_combination_version(
        "combo.gates", "证据门禁组合", "", 1, refs,
        {"initial_cash": 100000, "max_single_position_pct": 15,
         "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
         "max_drawdown_pct": 8}, actor="tester",
    )
    repo.transition_lifecycle("combo.gates", 1, StrategyLifecycle.RESEARCH, "tester", "研究")
    with pytest.raises(ValueError, match="缺少验证证据：backtest_report_id"):
        repo.transition_lifecycle("combo.gates", 1, StrategyLifecycle.BACKTEST_VALIDATED,
                                  "tester", "无回测报告")

    repo.register_validation_evidence(
        "gate-bt", "combo.gates", 1, "backtest", "test_backtest", "bt-1",
        {"run_id": "bt-1", "passed": True},
    )
    bt = {"backtest_report_id": "gate-bt"}
    repo.transition_lifecycle("combo.gates", 1, StrategyLifecycle.BACKTEST_VALIDATED,
                              "tester", "回测通过", bt)
    repo.transition_lifecycle("combo.gates", 1, StrategyLifecycle.PAPER_VALIDATING,
                              "tester", "进入模拟验证", bt)
    with pytest.raises(ValueError, match="缺少验证证据：paper_report_id"):
        repo.transition_lifecycle("combo.gates", 1, StrategyLifecycle.PENDING_APPROVAL,
                                  "tester", "缺少模拟报告", bt)

    repo.register_validation_evidence(
        "gate-paper", "combo.gates", 1, "paper", "test_paper", "paper-1",
        {"run_id": "paper-1", "passed": True},
    )
    risk = repo.register_validation_evidence(
        "gate-risk", "combo.gates", 1, "risk_review", "test_risk", "risk-1",
        {"report_id": "risk-1", "passed": True},
    )
    approval_evidence = {**bt, "paper_report_id": "gate-paper", "risk_review_id": risk["evidence_id"]}
    repo.transition_lifecycle("combo.gates", 1, StrategyLifecycle.PENDING_APPROVAL,
                              "tester", "申请审批", approval_evidence)
    approved = repo.transition_lifecycle("combo.gates", 1, StrategyLifecycle.APPROVED,
                                         "tester", "批准", approval_evidence)
    assert approved["lifecycle"] == "approved"
