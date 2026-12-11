from __future__ import annotations

import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.routers import backtest, strategy_sets
from stock_analysis import strategy_repository as repo
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion


def _client(monkeypatch):
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    # 2026-12-08 适配：选债快照复盘新增 _forward_performance_batch 前向行情查询，
    # 直接读 daily_bar 表；内存库缺表会让 review 路由 500。按生产 schema 建空表，
    # 无数据时候选返回 no-data 状态，不影响用例断言语义。
    connection.execute(
        """CREATE TABLE IF NOT EXISTS daily_bar(
             asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL,
             close REAL, volume REAL, PRIMARY KEY(asset, code, date))""")
    connection.commit()
    monkeypatch.setattr(repo.store, "connect", lambda: connection)
    app = FastAPI()
    app.include_router(backtest.bp)
    app.include_router(strategy_sets.bp)
    return TestClient(app), connection


def _create_strategy():
    return repo.create_version(
        StrategyVersion(
            strategy_id="api.trade",
            version=1,
            kind=StrategyKind.TRADING,
            lifecycle=StrategyLifecycle.DRAFT,
            definition={"entry": {"macd": "red"}, "risk": {"max_loss": 0.02}},
        ),
        "API测试策略",
        actor="api-test",
    )


def test_strategy_definition_read_routes(monkeypatch):
    client, _ = _client(monkeypatch)
    created = _create_strategy()

    detail = client.get("/api/strategy/definitions/api.trade")
    assert detail.status_code == 200
    assert detail.json()["digest"] == created["digest"]
    assert detail.json()["snapshot"]["definition"]["risk"]["max_loss"] == 0.02

    versions = client.get("/api/strategy/definitions/api.trade/versions?limit=10")
    assert versions.status_code == 200
    assert [item["version"] for item in versions.json()["versions"]] == [1]

    events = client.get("/api/strategy/definitions/api.trade/versions/1/events")
    assert events.status_code == 200
    assert events.json()["events"][0]["to_status"] == "draft"


def test_strategy_definition_routes_return_consistent_errors(monkeypatch):
    client, _ = _client(monkeypatch)

    missing = client.get("/api/strategy/definitions/not-found")
    assert missing.status_code == 400
    assert missing.json() == {"ok": False, "error": "未找到策略定义版本"}

    invalid_id = client.get("/api/strategy/definitions/bad%20id/versions")
    assert invalid_id.status_code == 400
    assert invalid_id.json()["ok"] is False

    invalid_limit = client.get("/api/strategy/definitions/api.trade/versions?limit=0")
    assert invalid_limit.status_code == 422


def test_strategy_lifecycle_audit_and_evidence_routes(monkeypatch):
    client, _ = _client(monkeypatch)
    _create_strategy()
    evidence = repo.register_validation_evidence(
        "api-bt-1", "api.trade", 1, "backtest", "backtest_run", "run-1",
        {"run_id": "run-1", "metrics": {"trades": 12}},
    )
    assert evidence["status"] == "valid"

    audit = client.get("/api/strategy/definitions/api.trade/versions/1/audit")
    assert audit.status_code == 200
    assert audit.json()["consistent"] is True

    evidence_response = client.get("/api/strategy/definitions/api.trade/versions/1/evidence")
    assert evidence_response.status_code == 200
    assert evidence_response.json()["evidence"][0]["evidence_id"] == "api-bt-1"
    assert evidence_response.json()["evidence"][0]["content_digest"]


def test_paper_run_api_creates_and_lists_isolated_account(monkeypatch):
    from stock_analysis.strategy_domain import StrategyCombination

    client, _ = _client(monkeypatch)
    for strategy_id, kind in (("api.select", StrategyKind.SELECTION),
                              ("api.trade", StrategyKind.TRADING)):
        repo.create_version(
            StrategyVersion(strategy_id=strategy_id, version=1, kind=kind,
                            lifecycle=StrategyLifecycle.RESEARCH, definition={"id": strategy_id}),
            strategy_id, actor="api-test",
        )
        repo.transition_lifecycle(strategy_id, 1, StrategyLifecycle.BACKTEST_VALIDATED,
                                  "validator", "回测通过")
    combination = StrategyCombination(
        strategy_id="api.combo", name="API组合",
        selection_strategy_id="api.select", selection_version=1,
        trading_strategy_id="api.trade", trading_version=1,
    )
    repo.create_combination_version(combination, 1, actor="api-test")
    repo.transition_lifecycle("api.combo", 1, StrategyLifecycle.RESEARCH, "researcher", "研究")
    repo.transition_lifecycle("api.combo", 1, StrategyLifecycle.BACKTEST_VALIDATED, "validator", "回测")
    repo.transition_lifecycle("api.combo", 1, StrategyLifecycle.PAPER_VALIDATING, "operator", "模拟")

    created = client.post(
        "/api/strategy/definitions/api.combo/versions/1/paper-runs",
        json={"initial_cash": 150000, "created_by": "api-test"},
    )
    assert created.status_code == 200
    assert created.json()["state"] == "configured"
    assert created.json()["execution_connected"] is False

    listed = client.get("/api/strategy/definitions/api.combo/paper-runs")
    assert listed.status_code == 200
    assert len(listed.json()["instances"]) == 1
    assert listed.json()["instances"][0]["account_id"] == created.json()["account_id"]


def test_backtest_run_detail_returns_saved_report_snapshot(monkeypatch):
    client, _ = _client(monkeypatch)
    backtest._record_backtest_run(
        "strategy", "123001,123002", "15",
        {"total_return": 0.12, "max_drawdown": -0.04, "win_rate": 0.6, "trades": 18},
        strategy="typed-combo-v1",
        detail={"validation": {"oos_folds": 4}, "risk": {"max_loss": 0.02}},
    )
    history = client.get("/api/backtest/runs")
    assert history.status_code == 200
    run_id = history.json()["runs"][0]["id"]
    report = client.get(f"/api/backtest/runs/{run_id}")
    assert report.status_code == 200
    assert report.json()["report"]["validation"]["oos_folds"] == 4


def test_four_part_strategy_asset_and_combination_write_routes(monkeypatch):
    client, _ = _client(monkeypatch)
    kinds = ("selection", "buy", "sell", "risk")
    refs = {}
    for kind in kinds:
        response = client.post("/api/strategy/assets", json={
            "strategy_id": f"api.{kind}", "kind": kind, "name": f"{kind}策略",
            "definition": {"rules": {"kind": kind}}, "reason": "API写入测试",
        })
        assert response.status_code == 200
        assert response.json()["kind"] == kind
        refs[kind] = {"strategy_id": f"api.{kind}", "version": 1}

    created = client.post("/api/strategy/combinations", json={
        "strategy_id": "api.combo-four", "name": "四策略组合",
        "refs": refs,
        "account": {"initial_cash": 200000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "actor": "api-test", "reason": "创建组合",
    })
    assert created.status_code == 200
    assert created.json()["kind"] == "combination"
    assert created.json()["snapshot"]["definition"]["refs"]["risk"]["strategy_id"] == "api.risk"

    overview = client.get("/api/strategy/combination-center/overview")
    assert overview.status_code == 200
    assert any(x["strategy_id"] == "api.combo-four" for x in overview.json()["combinations"])

    next_version = client.post("/api/strategy/combinations/api.combo-four/versions", json={
        "parent_version": 1, "name": "四策略组合", "refs": refs,
        "account": {"initial_cash": 250000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 1.8,
                    "max_drawdown_pct": 8},
        "actor": "api-test", "reason": "调整风险参数",
    })
    assert next_version.status_code == 200
    assert next_version.json()["version"] == 2
    assert next_version.json()["snapshot"]["parent_version"] == 1


def test_four_part_combination_api_rejects_wrong_strategy_type(monkeypatch):
    client, _ = _client(monkeypatch)
    for kind in ("selection", "buy", "sell", "risk"):
        client.post("/api/strategy/assets", json={
            "strategy_id": f"wrong.{kind}", "kind": kind, "name": kind,
            "definition": {"enabled": True}, "reason": "test",
        })
    refs = {kind: {"strategy_id": f"wrong.{kind}", "version": 1}
            for kind in ("selection", "buy", "sell", "risk")}
    refs["risk"] = {"strategy_id": "wrong.buy", "version": 1}
    response = client.post("/api/strategy/combinations", json={
        "strategy_id": "wrong.combo", "name": "错误组合", "refs": refs,
        "account": {"initial_cash": 100000, "max_trade_loss_pct": 2},
        "reason": "wrong type",
    })
    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert repo.get_version("wrong.combo") is None


def test_combination_risk_review_persists_only_passing_evidence(monkeypatch):
    from stock_analysis.strategy_set_presets import AccountParams
    client, connection = _client(monkeypatch)
    refs = {}
    for kind in ("selection", "buy", "sell", "risk"):
        strategy_id = f"risk.{kind}"
        definitions = {
            "selection": {"target_count": 10},
            "buy": {"entry_rules": {"entry_style": "test"}},
            "sell": {"exit_rules": {"stop_loss_pct": 0.02}},
            "risk": {"account": AccountParams().__dict__, "risk_rules": {"max_trade_risk_ratio": 0.02}},
        }
        client.post("/api/strategy/assets", json={
            "strategy_id": strategy_id, "kind": kind, "name": kind,
            "definition": definitions[kind], "reason": "risk test",
        })
        refs[kind] = {"strategy_id": strategy_id, "version": 1}
    created = client.post("/api/strategy/combinations", json={
        "strategy_id": "risk.combo", "name": "风险检查组合", "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "reason": "risk test",
    })
    assert created.status_code == 200

    review = client.post("/api/strategy/combinations/risk.combo/versions/1/risk-review", json={})
    assert review.status_code == 200
    assert review.json()["report"]["passed"] is True
    assert review.json()["evidence"]["evidence_kind"] == "risk_review"

    evidence = client.get("/api/strategy/definitions/risk.combo/versions/1/evidence")
    assert evidence.status_code == 200
    assert evidence.json()["evidence"][0]["evidence_id"] == review.json()["report"]["report_id"]
    assert repo.has_valid_server_risk_review("risk.combo", 1) is True

    # A modified report body must no longer satisfy the run-creation gate.
    connection.execute(
        "UPDATE strategy_validation_evidence SET report_json='{}' WHERE evidence_id=?",
        (review.json()["report"]["report_id"],),
    )
    connection.commit()
    assert repo.has_valid_server_risk_review("risk.combo", 1) is False


def test_combination_risk_review_does_not_register_failed_report_as_evidence(monkeypatch):
    client, _ = _client(monkeypatch)
    refs = {}
    for kind in ("selection", "buy", "sell", "risk"):
        strategy_id = f"riskfail.{kind}"
        definitions = {
            "selection": {"target_count": 10},
            "buy": {"entry_rules": {"entry_style": "test"}},
            "sell": {"exit_rules": {"stop_loss_pct": 0.02}},
            "risk": {"risk_rules": {"max_trade_risk_ratio": 0.02}},
        }
        client.post("/api/strategy/assets", json={
            "strategy_id": strategy_id, "kind": kind, "name": kind,
            "definition": definitions[kind], "reason": "risk fail test",
        })
        refs[kind] = {"strategy_id": strategy_id, "version": 1}
    repo.transition_lifecycle("riskfail.risk", 1, StrategyLifecycle.DISABLED,
                              "tester", "测试风控资产停用")
    client.post("/api/strategy/combinations", json={
        "strategy_id": "riskfail.combo", "name": "引用停用风控策略", "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "reason": "risk fail test",
    })
    review = client.post("/api/strategy/combinations/riskfail.combo/versions/1/risk-review", json={})
    assert review.status_code == 200
    assert review.json()["report"]["passed"] is False
    assert review.json()["evidence"] is None
    evidence = client.get("/api/strategy/definitions/riskfail.combo/versions/1/evidence")
    assert evidence.json()["evidence"] == []


def test_legacy_strategy_migration_api_is_idempotent(monkeypatch):
    from stock_analysis import strategy_set_presets

    monkeypatch.setattr(strategy_set_presets, "PRESETS", strategy_set_presets.PRESETS[:2])
    client, _ = _client(monkeypatch)
    first = client.post("/api/strategy/assets/import-legacy")
    second = client.post("/api/strategy/assets/import-legacy")
    assert first.status_code == 200
    assert first.json()["total"] == 8
    assert first.json()["created"] == 8
    assert first.json()["approval_granted"] is False
    assert second.json()["created"] == 0
    assets = client.get("/api/strategy/assets")
    assert assets.status_code == 200
    assert assets.json()["total"] == 8


def test_combination_selection_pool_routes_persist_independent_ten_bond_snapshot(monkeypatch):
    from stock_analysis import strategy_selection

    # daily_bar 已由 _client fixture 统一建表（2026-12-08 合并去重：
    # 远程用例内联建表与 fixture 重复，导致 already exists 报错）。
    client, connection = _client(monkeypatch)
    definitions = {
        "selection": {"target_count": 10, "filters": {"min_amount": 20, "min_price": 90,
            "max_price": 150, "max_premium": 30, "min_history_days": 0,
            "require_stock_linkage": True}, "ranking": {"weights": {"amount": .3,
            "relative_strength": .25, "support": .2, "momentum": .15, "volume": .1}}},
        "buy": {"entry_rules": {"macd": True}},
        "sell": {"exit_rules": {"stop_loss_pct": .02}},
        "risk": {"risk_rules": {"max_trade_risk_ratio": .02}},
    }
    refs = {}
    for kind, definition in definitions.items():
        strategy_id = "routepool." + kind
        response = client.post("/api/strategy/assets", json={
            "strategy_id": strategy_id, "kind": kind, "name": kind,
            "definition": definition, "reason": "pool route test",
        })
        assert response.status_code == 200
        refs[kind] = {"strategy_id": strategy_id, "version": 1}
    created = client.post("/api/strategy/combinations", json={
        "strategy_id": "routepool.combo", "name": "组合池测试", "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
            "max_total_exposure_pct": 60, "max_trade_loss_pct": 2, "max_drawdown_pct": 8},
        "reason": "pool route test",
    })
    assert created.status_code == 200

    candidates = []
    for index in range(12):
        candidates.append({
            "code": f"{index + 1:06d}", "name": f"债券{index}", "price": 110,
            "amount": 10 if index == 0 else 30, "premium": 10,
            "stock_linkage": "bond_stock_both_up", "profile_known": True,
            "score_parts": {"liquidity": 10, "stock_strength": 8, "stock_linkage_15m": 4,
                "kdj_15m": 10, "bond_momentum": 6, "rebound": 8,
                "macd_acceleration_15m": 8, "macd_5m": 5, "volume": 8},
            "reasons": ["15分钟MACD红区"],
        })
    monkeypatch.setattr(strategy_selection, "_fetch_spot", lambda: object())
    monkeypatch.setattr(strategy_selection.paper_watchlist, "rank_watchlist_candidates",
        lambda spot, limit=100: {"candidates": candidates, "excluded": [],
            "as_of": "2026-12-07T10:00:00+08:00", "rule_version": "test"})

    run = client.post("/api/strategy/combinations/routepool.combo/selection-pool/run",
                      json={"version": 1})
    assert run.status_code == 200
    assert run.json()["selected_count"] == 10
    assert run.json()["excluded_count"] == 2
    assert run.json()["market_state"] == "not_checked"

    pool = client.get("/api/strategy/combinations/routepool.combo/selection-pool")
    assert pool.status_code == 200
    assert pool.json()["current"]["selected_count"] == 10
    assert len(pool.json()["current"]["items"]) == 12
    assert len(pool.json()["current"]["selected_items"]) == 10
    assert len(pool.json()["current"]["excluded_items"]) == 2
    assert any("未进入前10名" in reason
               for item in pool.json()["current"]["excluded_items"]
               for reason in item["reasons"])
    assert any("成交额低于策略下限" in reason
               for item in pool.json()["current"]["excluded_items"]
               for reason in item["reasons"])
    assert pool.json()["current"]["market_state"] == "not_checked"
    assert len(pool.json()["changes"]) == 10
    review = client.get(
        f"/api/strategy/combinations/routepool.combo/selection-pool/runs/{run.json()['run_id']}/review"
    )
    assert review.status_code == 200
    assert len(review.json()["candidates"]) == 12
    assert review.json()["market_state"] == "not_checked"

def _create_four_part_combo_for_atomic_test(client, prefix: str):
    refs = {}
    for kind in ("selection", "buy", "sell", "risk"):
        response = client.post("/api/strategy/assets", json={
            "strategy_id": f"{prefix}.{kind}", "kind": kind, "name": f"{kind}策略",
            "definition": {"target_count": 10} if kind == "selection" else {"enabled": True},
            "reason": "atomic fixture",
        })
        assert response.status_code == 200
        refs[kind] = {"strategy_id": f"{prefix}.{kind}", "version": 1}
    created = client.post("/api/strategy/combinations", json={
        "strategy_id": f"{prefix}.combo", "name": "原子事务测试组合",
        "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "reason": "atomic fixture",
    })
    assert created.status_code == 200
    return refs


def test_atomic_selection_binding_creates_both_versions_and_pins_exact_version(monkeypatch):
    client, _ = _client(monkeypatch)
    refs = _create_four_part_combo_for_atomic_test(client, "atomic.success")
    refs = {**refs, "selection": {"strategy_id": "atomic.success.selection", "version": 2}}
    response = client.post("/api/strategy/combinations/atomic.success.combo/versions/with-selection", json={
        "parent_version": 1, "name": "原子事务测试组合", "description": "",
        "refs": refs,
        "account": {"initial_cash": 120000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "actor": "api-test", "reason": "更新选债规则",
        "selection": {
            "strategy_id": "atomic.success.selection", "name": "选债策略",
            "definition": {"target_count": 10, "filters": {"min_amount": 20000000}},
            "parameters": {"min_amount": 20000000}, "expected_parent_version": 1,
        },
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["transactional"] is True
    assert payload["selection"]["version"] == 2
    assert payload["combination"]["version"] == 2
    definition = payload["combination"]["snapshot"]["definition"]
    assert definition["refs"]["selection"] == {
        "strategy_id": "atomic.success.selection", "version": 2,
    }
    assert repo.get_version("atomic.success.selection")["version"] == 2
    assert repo.get_version("atomic.success.combo")["version"] == 2


def test_atomic_selection_binding_rolls_back_selection_when_combination_insert_fails(monkeypatch):
    client, _ = _client(monkeypatch)
    refs = _create_four_part_combo_for_atomic_test(client, "atomic.rollback")
    refs = {
        **refs,
        "selection": {"strategy_id": "atomic.rollback.selection", "version": 2},
        "buy": {"strategy_id": "atomic.rollback.missing-buy", "version": 1},
    }
    response = client.post("/api/strategy/combinations/atomic.rollback.combo/versions/with-selection", json={
        "parent_version": 1, "name": "原子事务测试组合", "description": "",
        "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "actor": "api-test", "reason": "故意触发组合引用校验失败",
        "selection": {
            "strategy_id": "atomic.rollback.selection", "name": "选债策略",
            "definition": {"target_count": 10}, "parameters": {},
            "expected_parent_version": 1,
        },
    })
    assert response.status_code == 400
    assert "不存在" in response.json()["error"]
    assert repo.get_version("atomic.rollback.selection")["version"] == 1
    assert repo.get_version("atomic.rollback.combo")["version"] == 1
    assert repo.list_versions("atomic.rollback.selection") == [repo.get_version("atomic.rollback.selection")]

def test_four_part_run_creation_requires_current_version_risk_review_evidence(monkeypatch):
    client, _ = _client(monkeypatch)
    refs = {}
    for kind in ("selection", "buy", "sell", "risk"):
        strategy_id = f"run-gate.{kind}"
        definition = {
            "selection": {"target_count": 10},
            "buy": {"entry_rules": {"macd": True}},
            "sell": {"exit_rules": {"stop_loss_pct": 0.02}},
            "risk": {"risk_rules": {"max_trade_risk_ratio": 0.02}},
        }[kind]
        response = client.post("/api/strategy/assets", json={
            "strategy_id": strategy_id, "kind": kind, "name": kind,
            "definition": definition, "reason": "run gate test",
        })
        assert response.status_code == 200
        refs[kind] = {"strategy_id": strategy_id, "version": 1}
    created = client.post("/api/strategy/combinations", json={
        "strategy_id": "run-gate.combo", "name": "运行门禁组合",
        "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "reason": "run gate test",
    })
    assert created.status_code == 200
    response = client.post("/api/strategy/runs", json={
        "combination_id": "run-gate.combo", "combination_version": 1,
        "initial_cash": 100000, "actor": "api-test",
    })
    assert response.status_code == 400
    assert "服务端风控预审报告" in response.json()["error"]
    assert repo.list_paper_run_instances("run-gate.combo") == []

def test_atomic_buy_sell_risk_binding_creates_strategy_and_combination_versions(monkeypatch):
    from stock_analysis.strategy_set_rules import RuleParams
    client, _ = _client(monkeypatch)
    refs = _create_four_part_combo_for_atomic_test(client, "atomic.part.success")
    refs = {**refs, "buy": {"strategy_id": "atomic.part.success.buy", "version": 2}}
    response = client.post("/api/strategy/combinations/atomic.part.success.combo/versions/with-part", json={
        "part": "buy", "parent_version": 1, "name": "原子事务测试组合", "description": "",
        "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2, "max_drawdown_pct": 8},
        "actor": "api-test", "reason": "调整买入入场条件",
        "strategy": {
            "strategy_id": "atomic.part.success.buy", "name": "买入策略",
            "definition": {"entry_rules": {"j_bottom": 20}, "legacy_rules_snapshot": {**RuleParams().to_dict(), "j_bottom": 20}},
            "parameters": {}, "expected_parent_version": 1,
        },
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["transactional"] is True
    assert payload["strategy"]["version"] == 2
    assert payload["combination"]["version"] == 2
    assert payload["combination"]["snapshot"]["definition"]["refs"]["buy"]["version"] == 2
    assert repo.get_version("atomic.part.success.buy")["version"] == 2


def test_atomic_buy_sell_risk_binding_rolls_back_asset_when_combo_reference_invalid(monkeypatch):
    from stock_analysis.strategy_set_rules import RuleParams
    client, _ = _client(monkeypatch)
    refs = _create_four_part_combo_for_atomic_test(client, "atomic.part.rollback")
    refs = {
        **refs,
        "sell": {"strategy_id": "atomic.part.rollback.sell", "version": 2},
        "risk": {"strategy_id": "atomic.part.rollback.missing-risk", "version": 1},
    }
    response = client.post("/api/strategy/combinations/atomic.part.rollback.combo/versions/with-part", json={
        "part": "sell", "parent_version": 1, "name": "原子事务测试组合", "description": "",
        "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2, "max_drawdown_pct": 8},
        "actor": "api-test", "reason": "故意触发引用校验失败",
        "strategy": {
            "strategy_id": "atomic.part.rollback.sell", "name": "卖出策略",
            "definition": {"exit_rules": {"stop_loss_pct": 0.015}, "legacy_rules_snapshot": RuleParams().to_dict()},
            "parameters": {}, "expected_parent_version": 1,
        },
    })
    assert response.status_code == 400
    assert "不存在" in response.json()["error"]
    assert repo.get_version("atomic.part.rollback.sell")["version"] == 1
    assert repo.get_version("atomic.part.rollback.combo")["version"] == 1

def test_four_part_compiler_uses_buy_entry_and_sell_exit_snapshots_independently(monkeypatch):
    from stock_analysis import strategy_combo_adapter
    from stock_analysis.strategy_set_rules import RuleParams
    from stock_analysis.strategy_set_presets import AccountParams

    base_rules = RuleParams().to_dict()
    buy_rules = {**base_rules, "j_bottom": 18.0, "entry_style": "panic_rebound"}
    sell_rules = {**base_rules, "j_top": 91.0, "stop_loss_pct": 0.012}
    records = {
        "combo": {"kind": "combination", "lifecycle": "paper_validating",
                  "snapshot": {"name": "独立买卖策略", "definition": {
                      "refs": {kind: {"strategy_id": kind, "version": 1}
                               for kind in ("selection", "buy", "sell", "risk")},
                      "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                                  "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                                  "max_drawdown_pct": 8},
                  }}},
        "selection": {"kind": "selection", "lifecycle": "research", "snapshot": {
            "kind": "selection", "definition": {"legacy_strategy_id": "legacy", "legacy_version": 1,
                "target_count": 10, "selection": {"min_amount": 1000000, "min_hist_days": 1, "weights": {}}}}},
        "buy": {"kind": "buy", "lifecycle": "research", "snapshot": {"kind": "buy", "definition": {
            "legacy_strategy_id": "legacy", "legacy_version": 1, "legacy_rules_snapshot": buy_rules}}},
        "sell": {"kind": "sell", "lifecycle": "research", "snapshot": {"kind": "sell", "definition": {
            "legacy_strategy_id": "legacy", "legacy_version": 1, "legacy_rules_snapshot": sell_rules}}},
        "risk": {"kind": "risk", "lifecycle": "research", "snapshot": {"kind": "risk", "definition": {
            "legacy_strategy_id": "legacy", "legacy_version": 1, "account": AccountParams().__dict__,
            "risk_rules": {"max_trade_risk_ratio": 0.02}}}},
    }
    monkeypatch.setattr(strategy_combo_adapter.strategy_repository, "get_version",
                        lambda strategy_id, version=None: records.get(strategy_id))
    compiled = strategy_combo_adapter.compile_four_part_combination("combo", 1)
    assert compiled.strategy_set.rules.j_bottom == 18.0
    assert compiled.strategy_set.rules.entry_style == "panic_rebound"
    assert compiled.strategy_set.rules.j_top == 91.0
    assert compiled.strategy_set.rules.stop_loss_pct == 0.012

def test_risk_review_rejects_sell_stop_loss_above_risk_asset_budget(monkeypatch):
    from stock_analysis.strategy_set_presets import AccountParams
    client, _ = _client(monkeypatch)
    refs = {}
    definitions = {
        "selection": {"target_count": 10},
        "buy": {"entry_rules": {"entry_style": "test"}},
        "sell": {"exit_rules": {"stop_loss_pct": 0.015}},
        "risk": {"account": {**AccountParams().__dict__, "max_trade_risk_ratio": 0.01},
                 "risk_rules": {"max_trade_risk_ratio": 0.01}},
    }
    for kind, definition in definitions.items():
        strategy_id = f"riskbudget.{kind}"
        response = client.post("/api/strategy/assets", json={
            "strategy_id": strategy_id, "kind": kind, "name": kind,
            "definition": definition, "reason": "risk budget test",
        })
        assert response.status_code == 200
        refs[kind] = {"strategy_id": strategy_id, "version": 1}
    created = client.post("/api/strategy/combinations", json={
        "strategy_id": "riskbudget.combo", "name": "止损风险预算测试", "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "reason": "risk budget test",
    })
    assert created.status_code == 200
    review = client.post("/api/strategy/combinations/riskbudget.combo/versions/1/risk-review", json={})
    assert review.status_code == 200
    assert review.json()["report"]["passed"] is False
    assert any(item["check"] == "sell_stop_loss_within_risk_asset" and not item["passed"]
               for item in review.json()["report"]["checks"])
    assert review.json()["evidence"] is None

def test_paper_run_compensation_removes_partial_instance_and_ledger_rows(monkeypatch):
    from stock_analysis import strategy_run_ledger, strategy_run_lifecycle

    client, connection = _client(monkeypatch)
    _create_four_part_combo_for_atomic_test(client, "run.cleanup")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS strategy_run_instance (
            run_id TEXT PRIMARY KEY, combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL, account_id TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, selection_run_id TEXT NOT NULL DEFAULT ''
        )""")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS strategy_run_account (
            account_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
            initial_cash REAL NOT NULL, available_cash REAL NOT NULL,
            frozen_cash REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL
        )""")
    connection.execute(
        "INSERT INTO strategy_run_instance VALUES(?,?,?,?,?,?,?,?,?)",
        ("cleanup-run", "run.cleanup.combo", 1, "cleanup-account", "prepared",
         "api-test", "2026-12-08T10:00:00", "2026-12-08T10:00:00", "selection-run"),
    )
    connection.execute(
        "INSERT INTO strategy_run_account(account_id,run_id,initial_cash,available_cash,created_at) "
        "VALUES(?,?,?,?,?)",
        ("cleanup-account", "cleanup-run", 100000, 100000, "2026-12-08T10:00:00"),
    )
    connection.commit()
    strategy_run_lifecycle.ensure_schema()
    strategy_run_ledger.initialize_account("cleanup-run", 100000, 8)
    with connection:
        connection.execute(
            "INSERT INTO strategy_run_universe VALUES(?,?,?,?,?)",
            ("cleanup-run", "selection-run", "123001", 1, "2026-12-08T10:00:00"),
        )
        connection.execute(
            "INSERT INTO strategy_run_lifecycle_event(run_id,to_state,actor,reason,payload_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            ("cleanup-run", "prepared", "api-test", "test", "{}", "2026-12-08T10:00:00"),
        )

    repo.rollback_paper_run_instance("cleanup-run")

    assert repo.list_paper_run_instances("run.cleanup.combo") == []
    assert strategy_run_lifecycle.get_universe("cleanup-run") == []
    try:
        strategy_run_ledger.get_account("cleanup-run")
    except ValueError:
        pass
    else:
        raise AssertionError("compensation must remove the isolated ledger account")



def test_strategy_run_create_route_compensates_after_prepare_partial_write(monkeypatch):
    """Route-level failure after universe/event writes must remove every run artifact."""
    from stock_analysis import strategy_run_ledger, strategy_run_lifecycle

    client, connection = _client(monkeypatch)
    strategy_run_lifecycle.ensure_schema()
    strategy_run_ledger.ensure_schema()
    connection.execute("""
        CREATE TABLE IF NOT EXISTS strategy_run_instance (
            run_id TEXT PRIMARY KEY, combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL, account_id TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, selection_run_id TEXT NOT NULL DEFAULT ''
        )""")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS strategy_run_account (
            account_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
            initial_cash REAL NOT NULL, available_cash REAL NOT NULL,
            frozen_cash REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL
        )""")

    run_id = "route-cleanup-run"
    monkeypatch.setattr(repo, "get_version", lambda *_: {
        "kind": "combination",
        "snapshot": {"definition": {"account": {"initial_cash": 100000}}},
    })
    monkeypatch.setattr(repo, "has_valid_server_risk_review", lambda *_: True)

    def create_partial_instance(*args, **kwargs):
        connection.execute(
            """INSERT INTO strategy_run_instance
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (run_id, "route.cleanup.combo", 1, "route-cleanup-account",
             "configured", "api-test", "2026-12-08T10:00:00",
             "2026-12-08T10:00:00", "route-selection-run"),
        )
        connection.execute(
            """INSERT INTO strategy_run_account
               (account_id,run_id,initial_cash,available_cash,created_at)
               VALUES(?,?,?,?,?)""",
            ("route-cleanup-account", run_id, 100000, 100000,
             "2026-12-08T10:00:00"),
        )
        connection.commit()
        strategy_run_ledger.initialize_account(run_id, 100000, 8)
        return {"run_id": run_id, "combination_id": "route.cleanup.combo",
                "combination_version": 1, "state": "configured"}

    monkeypatch.setattr(repo, "create_paper_run_instance", create_partial_instance)

    def fail_after_partial_prepare(run_id_arg, actor="operator"):
        connection.execute(
            """INSERT INTO strategy_run_universe
               VALUES(?,?,?,?,?)""",
            (run_id_arg, "route-selection-run", "123001", 1,
             "2026-12-08T10:00:00"),
        )
        connection.execute(
            """INSERT INTO strategy_run_lifecycle_event
               (run_id,to_state,actor,reason,payload_json,created_at)
               VALUES(?,?,?,?,?,?)""",
            (run_id_arg, "prepared", actor, "partial test write", "{}",
             "2026-12-08T10:00:00"),
        )
        connection.commit()
        raise RuntimeError("injected failure after universe write")

    monkeypatch.setattr(strategy_run_lifecycle, "prepare_run", fail_after_partial_prepare)

    response = client.post("/api/strategy/runs", json={
        "combination_id": "route.cleanup.combo", "combination_version": 1,
    })

    assert response.status_code == 500
    assert connection.execute(
        "SELECT COUNT(*) FROM strategy_run_instance WHERE run_id=?", (run_id,)
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT COUNT(*) FROM strategy_run_account WHERE run_id=?", (run_id,)
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT COUNT(*) FROM strategy_run_universe WHERE run_id=?", (run_id,)
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT COUNT(*) FROM strategy_run_lifecycle_event WHERE run_id=?", (run_id,)
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_account WHERE run_id=?", (run_id,)
    ).fetchone()[0] == 0


def test_prepare_run_rejects_selection_snapshot_from_another_combination(monkeypatch):
    from stock_analysis import strategy_run_lifecycle, strategy_selection

    client, connection = _client(monkeypatch)
    _create_four_part_combo_for_atomic_test(client, "snapshot.binding")
    strategy_selection.ensure_schema()
    strategy_run_lifecycle.ensure_schema()
    connection.execute("""
        CREATE TABLE IF NOT EXISTS strategy_run_instance (
            run_id TEXT PRIMARY KEY, combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL, account_id TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, selection_run_id TEXT NOT NULL DEFAULT ''
        )""")
    connection.execute(
        """INSERT INTO strategy_run_instance
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("snapshot-binding-run", "snapshot.binding.combo", 1, "snapshot-binding-account",
         "configured", "api-test", "2026-12-08T10:00:00",
         "2026-12-08T10:00:00", "foreign-selection-run"),
    )
    connection.execute(
        """INSERT INTO strategy_combo_selection_run
           (run_id,combination_id,combination_version,selection_strategy_id,selection_version,
            as_of,rule_version,market_state,candidate_count,excluded_count,selected_count,
            state,reason,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("foreign-selection-run", "some.other.combo", 1, "snapshot.binding.selection", 1,
         "2026-12-08", "digest", "range", 10, 0, 10, "ready", "", "2026-12-08T10:00:00"),
    )
    connection.commit()

    try:
        strategy_run_lifecycle.prepare_run("snapshot-binding-run")
    except ValueError as exc:
        assert "所属组合或组合版本不匹配" in str(exc)
    else:
        raise AssertionError("a selection snapshot from another combination must be rejected")

    assert connection.execute(
        "SELECT COUNT(*) FROM strategy_run_universe WHERE run_id=?",
        ("snapshot-binding-run",),
    ).fetchone()[0] == 0


def test_four_part_combination_risk_snapshot_and_run_creation_end_to_end(monkeypatch):
    from stock_analysis import strategy_selection, strategy_run_lifecycle
    from stock_analysis.strategy_domain import StrategyLifecycle
    from stock_analysis.strategy_set_presets import AccountParams

    client, connection = _client(monkeypatch)
    refs = {}
    definitions = {
        "selection": {"target_count": 10, "filters": {}, "ranking": {"weights": {}}},
        "buy": {"entry_rules": {"entry_style": "test"}, "legacy_rules_snapshot": {}},
        "sell": {"exit_rules": {"stop_loss_pct": 0.02}, "legacy_rules_snapshot": {}},
        "risk": {"account": AccountParams().__dict__,
                 "risk_rules": {"max_trade_risk_ratio": 0.02}},
    }
    for kind in ("selection", "buy", "sell", "risk"):
        strategy_id = f"e2e.{kind}"
        created_asset = client.post("/api/strategy/assets", json={
            "strategy_id": strategy_id, "kind": kind, "name": kind,
            "definition": definitions[kind], "reason": "e2e",
        })
        assert created_asset.status_code == 200
        refs[kind] = {"strategy_id": strategy_id, "version": 1}

    created_combo = client.post("/api/strategy/combinations", json={
        "strategy_id": "e2e.combo", "name": "E2E组合", "refs": refs,
        "account": {"initial_cash": 100000, "max_single_position_pct": 15,
                    "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
                    "max_drawdown_pct": 8},
        "reason": "e2e",
    })
    assert created_combo.status_code == 200
    # 2026-12-12 适配（根因）：新契约要求四件套组合（definition 含 refs）向
    # BACKTEST_VALIDATED / PAPER_VALIDATING 迁移时必须携带「已注册」的回测证据，
    # 即先用 repo.register_validation_evidence 把报告写入 strategy_validation_evidence
    # 表（kind=backtest、status=valid、绑定 e2e.combo v1），再在 transition_lifecycle
    # 的 evidence 中传 backtest_report_id；旧写法直接裸迁移会报
    # 「生命周期变更缺少验证证据：backtest_report_id」。参照
    # test_strategy_repository.py::test_four_part_lifecycle_requires_scoped_backtest_paper_and_risk_evidence 的正确用法。
    # 注册的回测证据内容：模拟一份服务端回测报告快照（服务端按内容计算摘要留档）。
    backtest_evidence = repo.register_validation_evidence(
        "e2e-combo-bt", "e2e.combo", 1, "backtest", "test_backtest", "e2e-bt-run",
        {"run_id": "e2e-bt-run", "passed": True, "metrics": {"trades": 30}},
    )
    # 迁移证据字典：仅 backtest_report_id 指向已注册的证据 ID（RESEARCH 迁移无需证据）。
    combo_backtest_evidence = {"backtest_report_id": backtest_evidence["evidence_id"]}
    for state, actor, reason, evidence in (
        (StrategyLifecycle.RESEARCH, "researcher", "研究", None),
        (StrategyLifecycle.BACKTEST_VALIDATED, "validator", "回测验证", combo_backtest_evidence),
        (StrategyLifecycle.PAPER_VALIDATING, "operator", "进入模拟验证", combo_backtest_evidence),
    ):
        repo.transition_lifecycle("e2e.combo", 1, state, actor, reason, evidence)

    strategy_selection.ensure_schema()
    selection_digest = repo.get_version("e2e.selection", 1)["digest"]
    selection_run_id = "e2e-selection-run"
    connection.execute(
        """INSERT INTO strategy_combo_selection_run
           (run_id,combination_id,combination_version,selection_strategy_id,selection_version,
            as_of,rule_version,market_state,candidate_count,excluded_count,selected_count,
            state,reason,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (selection_run_id, "e2e.combo", 1, "e2e.selection", 1, "2026-12-08",
         selection_digest, "range", 10, 0, 10, "ready", "", "2026-12-08T10:00:00"),
    )
    for index in range(10):
        code = f"123{index:03d}"
        connection.execute(
            """INSERT INTO strategy_combo_selection_item
               (run_id,code,name,rank_order,selected,score,score_parts_json,reasons_json,snapshot_json)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (selection_run_id, code, f"转债{index}", index + 1, 1,
             90 - index, "{}", '["测试入选"]', "{}"),
        )
    connection.commit()

    review = client.post("/api/strategy/combinations/e2e.combo/versions/1/risk-review", json={})
    assert review.status_code == 200
    assert review.json()["report"]["passed"] is True
    assert repo.has_valid_server_risk_review("e2e.combo", 1) is True

    created_run = client.post("/api/strategy/runs", json={
        "combination_id": "e2e.combo", "combination_version": 1,
        "initial_cash": 100000, "actor": "api-test",
    })
    assert created_run.status_code == 200
    payload = created_run.json()
    assert payload["prepared"] is True
    assert payload["paper_only"] is True
    assert payload["selection_run_id"] == selection_run_id
    assert len(strategy_run_lifecycle.get_universe(payload["run_id"])) == 10
