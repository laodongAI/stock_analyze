from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from backend.strategy_v2.application.decision_runtime import (
    DecisionContext, SignalType, StrategyRuntime,
)
from backend.strategy_v2.application.v1_native_migration import MIGRATION_FEATURE, build_contract
from backend.stock_analysis.strategy_set_presets import PRESETS
from backend.strategy_v2.application.execution_model import ExecutionBar, NextBarExecutionModel
from backend.strategy_v2.application.risk_review import RiskReviewService
from backend.strategy_v2.application.unified_engine import UnifiedExecutionEngine
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.account_state import build_account_state_snapshot
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


def _expr_feature(key, op, value):
    return {"type": "operator", "op": op, "args": [
        {"type": "feature", "key": key}, {"type": "literal", "value": value},
    ]}


def _approved_snapshot(tmp_path, *, buy_confirm_bars=1, buy_cooldown_bars=0):
    path = str(tmp_path / "strategy-v2.db")
    strategies = SQLiteStrategyRepository(path)
    strategies._now = lambda: "2026-02-28T00:00:00+00:00"
    suites = SQLiteSuiteRepository(path)
    suites._now = lambda: "2026-03-01T00:00:00+00:00"
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    expressions = {
        "selection": _expr_feature("bond_rating", "EQ", "AA"),
        "buy": _expr_feature("macd_hist", "GT", 0),
        "sell": _expr_feature("macd_hist", "LT", 0),
        "risk": {"type": "operator", "op": "AND", "args": [
            _expr_feature("is_suspended", "EQ", False),
            _expr_feature("is_redeem_risk", "EQ", False),
            _expr_feature("bond_amount", "GT", 1000000),
            _expr_feature("remaining_years", "GT", 0.5),
        ]},
    }
    bindings = {}
    for kind, expression in expressions.items():
        validation = checker.validate(expression).as_dict()
        metadata = {"validation": validation}
        if kind == "selection":
            metadata["selection_config"] = {"target_count": 10}
        if kind == "buy":
            metadata["bar_signal_policy"] = {
                "confirm_bars": buy_confirm_bars, "cooldown_bars": buy_cooldown_bars,
            }
        if kind == "risk":
            metadata["risk_policy"] = {
                "max_trade_loss_pct": 2, "stop_loss_pct": 1.5, "max_single_bond_position_pct": 20,
                "max_total_position_pct": 70, "max_portfolio_drawdown_pct": 8,
            }
        version = strategies.create_asset(name=kind, strategy_type=kind,
            expression=expression, validation=validation, metadata=metadata)
        bindings[kind] = {"asset_id": version["asset_id"], "version": 1,
                          "content_hash": version["content_hash"]}
    suite = suites.create_suite("runtime suite", bindings)
    loader = lambda report_id: {
        "report_id": report_id, "status": "passed", "suite_hash": suite["content_hash"],
        "out_of_sample": True, "sample_count": 120, "report_hash": "a" * 64,
        "suite_version_created_at": suites.get_version(suite["suite_id"], 1)["created_at"],
        "out_of_sample_start": "2026-04-01T00:00:00+00:00",
        "window_start": "2026-04-01T00:00:00+00:00",
        "window_end": "2026-04-02T00:00:00+00:00", "window_type": "out_of_sample",
        "data_provenance": {
            "read_only": True, "point_in_time": True,
            "preflight": {"ready": True},
        },
        "account_state_evidence_schema_version": 1,
        "metrics": {
            "ledger_balanced": True, "max_drawdown_pct": 2, "max_trade_loss_pct": 1,
            "account_state_snapshot_count": 120, "account_state_snapshot_ready_count": 120,
            "account_state_snapshot_degraded_count": 0,
            "account_equity_curve_snapshot_count": 120,
            "account_equity_curve_ready_count": 120, "account_equity_curve_ready": True,
            "account_equity_curve_revision": "a" * 64,
            "fifo_lots_balanced": True, "fifo_reconciliation": {"balanced": True},
        },
        "execution_model": {"fill_rule": "next_executable_bar_only"},
    }
    report = RiskReviewService(suites, loader).review(suite["suite_id"], 1, backtest_report_id="bt-verified-1")
    assert report["status"] == "passed"
    approval = suites.approve(suite["suite_id"], 1, report["report_id"], "test-approver")
    snapshot = suites.create_snapshot(suite["suite_id"], 1, approval["approval_id"])
    return strategies, suites, snapshot


def _context(snapshot, *, macd_hist=0.2, position=0, timestamp=None, bar_index=0):
    timestamp = timestamp or datetime(2026, 3, 4, 10, 0, tzinfo=timezone.utc)
    account = {
        "account_id": "fixture-account", "cash": 10000, "frozen_cash": 0,
        "positions": ([{"symbol": "123001", "quantity": position,
                        "frozen_quantity": 0, "average_price": 100}] if position else []),
    }
    marks = ({"123001": {"price": 100, "timestamp": timestamp,
                         "source": "fixture", "source_revision": "fixture-v1",
                         "price_basis": "raw"}} if position else {})
    account_snapshot = build_account_state_snapshot(
        account, marks, as_of=timestamp, portfolio_drawdown_pct=2,
        equity_curve_revision="fixture-equity-v1",
    )
    return DecisionContext(
        run_id="paper-run-1", snapshot_id=snapshot["snapshot_id"],
        symbol="123001", timeframe="5m", as_of=timestamp,
        bar_timestamp=timestamp, closed_bar=True,
        features={
            "bond_rating": "AA", "bond_price": 100.0, "macd_hist": macd_hist,
            "is_suspended": False, "is_redeem_risk": False,
            "bond_amount": 2_000_000, "remaining_years": 2.0,
            "__meta__": {"closed_bar": True, "fresh": True, "validity": "valid",
                         "warmup_complete": True, "source": "test-fixture",
                         "source_revision": "test-v1", "price_basis": "raw",
                         "timeframe": "5m", "bar_timestamp": timestamp.isoformat(),
                         "as_of": timestamp.isoformat(),
                         "feature_validity": {"bond_rating": True, "macd_hist": True,
                           "is_suspended": True, "is_redeem_risk": True,
                           "bond_amount": True, "remaining_years": True},
                         "feature_fresh": {"bond_rating": True, "macd_hist": True,
                           "is_suspended": True, "is_redeem_risk": True,
                           "bond_amount": True, "remaining_years": True},
                         "feature_warmup_complete": {"bond_rating": True, "macd_hist": True,
                           "is_suspended": True, "is_redeem_risk": True,
                           "bond_amount": True, "remaining_years": True}},
        },
        position_quantity=position, available_cash=10000,
        account_id="fixture-account", account_state_snapshot=account_snapshot, bar_index=bar_index,
        risk_state={"estimated_loss_pct": 1, "single_bond_position_pct": 5,
                    "total_position_pct": 30, "portfolio_drawdown_pct": 2},
    )


def test_runtime_uses_exact_approved_snapshot_and_emits_buy_signal(tmp_path) -> None:
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    runtime = StrategyRuntime(strategies, suites)
    result = runtime.evaluate(_context(snapshot))
    assert result.signal is SignalType.BUY
    assert result.evidence["suite_hash"] == snapshot["suite_hash"]
    assert result.strategy_bindings["buy"]["version"] == 1



def test_runtime_allows_partial_snapshot_when_every_required_feature_is_valid(tmp_path) -> None:
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    runtime = StrategyRuntime(strategies, suites)
    context = _context(snapshot)
    features = dict(context.features)
    features["optional_unmapped_feature"] = None
    metadata = dict(features["__meta__"])
    metadata["validity"] = "partial"
    metadata["feature_validity"] = {
        **metadata["feature_validity"], "optional_unmapped_feature": False,
    }
    metadata["feature_fresh"] = {
        **metadata["feature_fresh"], "optional_unmapped_feature": False,
    }
    metadata["feature_warmup_complete"] = {
        **metadata["feature_warmup_complete"], "optional_unmapped_feature": False,
    }
    features["__meta__"] = metadata
    partial = DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "features": features,
    })

    result = runtime.evaluate(partial)

    assert result.signal is SignalType.BUY


def test_runtime_blocks_unknown_risk_and_unclosed_bar(tmp_path) -> None:
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    runtime = StrategyRuntime(strategies, suites)
    context = _context(snapshot)
    missing = dict(context.features)
    missing.pop("is_suspended")
    blocked = runtime.evaluate(DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "features": missing,
    }))
    assert blocked.signal is SignalType.BLOCKED
    unclosed = runtime.evaluate(DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "closed_bar": False,
    }))
    assert unclosed.reason_code == "BAR_NOT_CLOSED"


def test_unified_engine_uses_next_bar_and_paper_ledger(tmp_path) -> None:
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    accounts = SQLitePaperAccountRepository(str(tmp_path / "strategy-v2.db"))
    account = accounts.create_account("paper", 10000)
    engine = UnifiedExecutionEngine(StrategyRuntime(strategies, suites), NextBarExecutionModel(), accounts)
    context = _context(snapshot)
    next_time = context.bar_timestamp + timedelta(minutes=5)
    result = engine.process_bar(context, account_id=account["account_id"],
        future_bars=[ExecutionBar(next_time, 100, 101, 99, 100, 1000, volume_trusted=True, status_trusted=True, limits_trusted=True, limit_up=120, limit_down=80)],
        order_quantity=20, participation_rate=1, slippage_bps=0, fee_rate=0)
    assert result.decision.signal is SignalType.BUY
    assert result.decision.evidence["risk_state_blockers"] == []
    assert result.execution is not None and result.execution.fills[0].timestamp > context.bar_timestamp
    assert result.order is not None and result.order["status"] == "filled"
    assert result.fills[0]["timestamp"] == next_time.isoformat()
    curve = accounts.list_equity_snapshots(account["account_id"])
    assert len(curve) == 1
    assert curve[0]["equity"] == 10000
    assert result.decision.evidence["account_state_snapshot"]["quality_status"] == "valid"
    assert accounts.reconcile_account(account["account_id"])["balanced"] is True


def test_runtime_forces_sell_when_single_trade_loss_limit_is_breached(tmp_path) -> None:
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    runtime = StrategyRuntime(strategies, suites)
    context = _context(snapshot, macd_hist=0.2, position=10)
    context = DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "risk_state": {
            "estimated_loss_pct": 2.1, "single_bond_position_pct": 5,
            "total_position_pct": 30, "portfolio_drawdown_pct": 2,
        },
    })
    result = runtime.evaluate(context)
    assert result.signal is SignalType.SELL
    assert result.reason_code == "MAX_TRADE_LOSS_EXIT"
    assert result.evidence["risk_state_blockers"][0]["field"] == "estimated_loss_pct"


def test_runtime_allows_exit_when_selection_or_opening_risk_state_is_unavailable(tmp_path) -> None:
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    runtime = StrategyRuntime(strategies, suites)
    context = _context(snapshot, macd_hist=-0.2, position=10)
    features = dict(context.features)
    features["bond_rating"] = "BBB"
    context = DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "features": features,
        "risk_state": {},
    })
    result = runtime.evaluate(context)
    assert result.signal is SignalType.SELL
    assert result.reason_code == "SELL_RULE_MATCH"


def test_research_snapshot_is_historical_backtest_only(tmp_path):
    strategies, suites, approved = _approved_snapshot(tmp_path)
    research = suites.create_research_snapshot(approved["suite_id"], approved["suite_version"])
    runtime = StrategyRuntime(strategies, suites)
    paper_context = _context(research)
    blocked = runtime.evaluate(paper_context)
    assert blocked.signal is SignalType.BLOCKED
    assert blocked.reason_code == "RESEARCH_SNAPSHOT_NOT_EXECUTABLE"

    backtest_context = DecisionContext(**{
        **{field: getattr(paper_context, field) for field in paper_context.__dataclass_fields__},
        "execution_mode": "backtest",
    })
    allowed = runtime.evaluate(backtest_context)
    assert allowed.signal is SignalType.BUY



def _native_runtime_fixture(snapshot_id="native-snapshot-1", *, ready=False):
    preset = PRESETS[0]
    bindings = {}
    versions = {}
    for kind in ("selection", "buy", "sell", "risk"):
        contract = build_contract(preset, kind)
        if ready:
            for mapping in contract.get("rule_mappings", []):
                mapping["status"] = "exact"
            contract["parity"] = {
                "exact": len(contract.get("rule_mappings", [])),
                "different": 0, "unsupported": 0, "status": "proven",
            }
            contract["execution_gate"] = {"status": "approved", "reason": "test gate"}
        asset_id = f"native-{kind}"
        version_hash = f"hash-{kind}"
        bindings[kind] = {
            "asset_id": asset_id, "version": 1, "content_hash": version_hash,
        }
        expression = {"type": "feature", "key": MIGRATION_FEATURE}
        validation = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression)
        versions[asset_id] = {
            "asset_id": asset_id, "version": 1, "content_hash": version_hash,
            "expression": expression,
            "dependencies": {"feature_dependencies": [], "contract_dependencies": {},
                             "node_contract_manifest_hash": validation.node_contract_manifest_hash},
            "metadata": {
                "migration_status": "native_ready" if ready else "blocked_until_native_evaluator",
                "native_contract": contract,
                "native_evaluator_ready": ready,
            },
        }
    snapshot = {
        "snapshot_id": snapshot_id, "snapshot_type": "approved",
        "bindings": bindings, "suite_hash": "suite-hash",
        "risk_report_hash": "risk-hash", "approval_id": "approval-id",
        "risk_report": {"checks": [{"code": "BACKTEST_OOS_AFTER_FREEZE", "passed": True}]},
    }

    class StrategyRepository:
        def get_version(self, asset_id, version):
            assert version == 1
            return versions[asset_id]

    class SuiteRepository:
        def get_snapshot(self, requested_id):
            assert requested_id == snapshot_id
            return snapshot

    return StrategyRepository(), SuiteRepository(), snapshot


def test_runtime_keeps_native_contract_blocked_until_exact_version_parity_is_approved():
    strategies, suites, snapshot = _native_runtime_fixture(ready=False)
    result = StrategyRuntime(strategies, suites).evaluate(_context(snapshot))
    assert result.signal is SignalType.BLOCKED
    assert result.reason_code == "NATIVE_CONTRACT_PARITY_NOT_PROVEN"
    assert result.evidence["parity"]["status"] == "not_proven"


def test_runtime_routes_all_four_ready_native_contracts_through_native_pipeline(monkeypatch):
    import backend.strategy_v2.application.decision_runtime as runtime_module

    strategies, suites, snapshot = _native_runtime_fixture(ready=True)
    context = _context(snapshot)
    feature_meta = dict(context.features["__meta__"])
    valid = dict(feature_meta["feature_validity"])
    for kind in ("buy", "sell"):
        contract = strategies.get_version(snapshot["bindings"][kind]["asset_id"], 1)["metadata"]["native_contract"]
        for key in contract.get("required_features", []):
            valid[key] = True
    feature_meta.update(feature_validity=valid, feature_fresh=dict(valid),
                        feature_warmup_complete=dict(valid))
    features = {**context.features, "__meta__": feature_meta}
    candidates = tuple({
        "symbol": f"123{i:03d}", "amount": 30_000_000 + i,
        "history_days": 20, "factor_values": {},
    } for i in range(10))
    context = DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "features": features,
        "market_snapshot_id": "market-snapshot-1",
        "candidate_universe": candidates,
        "candidate_universe_snapshot_id": "market-snapshot-1",
    })
    calls = {}

    def fake_native_pipeline(contracts, candidate_rows, **kwargs):
        calls["contract_kinds"] = set(contracts)
        calls["candidate_count"] = len(candidate_rows)
        calls["snapshot_id"] = kwargs["snapshot_id"]
        return {"action": "BUY", "reason_code": "NATIVE_BUY_READY"}

    monkeypatch.setattr(runtime_module, "evaluate_native_strategy_decision", fake_native_pipeline)
    result = StrategyRuntime(strategies, suites).evaluate(context)
    assert result.signal is SignalType.BUY
    assert result.reason_code == "NATIVE_BUY_READY"
    assert calls == {
        "contract_kinds": {"selection", "buy", "sell", "risk"},
        "candidate_count": 10,
        "snapshot_id": "market-snapshot-1",
    }
    assert result.evidence["native_decision"]["action"] == "BUY"


def test_runtime_blocks_native_combo_when_candidate_pool_snapshot_differs(monkeypatch):
    import backend.strategy_v2.application.decision_runtime as runtime_module

    strategies, suites, snapshot = _native_runtime_fixture(ready=True)
    context = _context(snapshot)
    valid = dict(context.features["__meta__"]["feature_validity"])
    for kind in ("buy", "sell"):
        contract = strategies.get_version(snapshot["bindings"][kind]["asset_id"], 1)["metadata"]["native_contract"]
        valid.update({key: True for key in contract.get("required_features", [])})
    features = {**context.features, "__meta__": {
        **context.features["__meta__"], "feature_validity": valid,
        "feature_fresh": dict(valid), "feature_warmup_complete": dict(valid),
    }}
    context = DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "features": features,
        "market_snapshot_id": "market-snapshot-1",
        "candidate_universe": tuple({"symbol": f"123{i:03d}", "amount": 1, "history_days": 1,
                                     "factor_values": {}} for i in range(10)),
        "candidate_universe_snapshot_id": "different-snapshot",
    })
    monkeypatch.setattr(runtime_module, "validate_native_contract", lambda *_args: None)
    result = StrategyRuntime(strategies, suites).evaluate(context)
    assert result.signal is SignalType.BLOCKED
    assert result.reason_code == "CANDIDATE_UNIVERSE_SNAPSHOT_MISMATCH"


def test_runtime_persists_consecutive_buy_confirmation_and_cooldown(tmp_path):
    strategies, suites, snapshot = _approved_snapshot(
        tmp_path, buy_confirm_bars=2, buy_cooldown_bars=1,
    )
    runtime = StrategyRuntime(strategies, suites)
    first = _context(snapshot, bar_index=0)
    first_result = runtime.evaluate(first)
    assert first_result.signal is SignalType.HOLD
    assert first_result.reason_code == "BUY_BAR_CONFIRMING"

    second_time = first.bar_timestamp + timedelta(minutes=5)
    second = _context(snapshot, timestamp=second_time, bar_index=1)
    second_result = runtime.evaluate(second)
    assert second_result.signal is SignalType.BUY

    third_time = second_time + timedelta(minutes=5)
    third = _context(snapshot, timestamp=third_time, bar_index=2)
    third_result = runtime.evaluate(third)
    assert third_result.signal is SignalType.HOLD
    assert third_result.reason_code == "BUY_BAR_CONFIRMING"


def test_missing_account_snapshot_blocks_new_buy_but_never_blocks_required_sell(tmp_path):
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    runtime = StrategyRuntime(strategies, suites)
    buy_context = _context(snapshot)
    missing_snapshot = DecisionContext(**{
        **{field: getattr(buy_context, field) for field in buy_context.__dataclass_fields__},
        "account_state_snapshot": None,
    })
    blocked = runtime.evaluate(missing_snapshot)
    assert blocked.signal is SignalType.BLOCKED
    assert blocked.reason_code == "ACCOUNT_STATE_NOT_READY"

    sell_context = _context(snapshot, macd_hist=-0.2, position=10, bar_index=1,
                            timestamp=buy_context.bar_timestamp + timedelta(minutes=5))
    missing_sell_snapshot = DecisionContext(**{
        **{field: getattr(sell_context, field) for field in sell_context.__dataclass_fields__},
        "account_state_snapshot": None,
    })
    exited = runtime.evaluate(missing_sell_snapshot)
    assert exited.signal is SignalType.SELL
    assert exited.reason_code == "SELL_RULE_MATCH"


def test_actionable_signal_requires_stable_bar_index_for_persistent_state(tmp_path):
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    context = _context(snapshot)
    context = DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "bar_index": None,
    })
    result = StrategyRuntime(strategies, suites).evaluate(context)
    assert result.signal is SignalType.BLOCKED
    assert result.reason_code == "BUY_BAR_STATE_UNAVAILABLE"


def test_paper_engine_can_exit_position_without_trusted_account_snapshot_or_signal_mark(tmp_path):
    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    accounts = SQLitePaperAccountRepository(str(tmp_path / "paper-exit.db"))
    account = accounts.create_account("paper exit", 10000)
    signal_time = datetime(2026, 3, 4, 9, 55, tzinfo=timezone.utc)
    buy = accounts.submit_order(
        account_id=account["account_id"], run_id="seed-run", snapshot_id="seed-snapshot",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="seed-buy", signal_timestamp=signal_time,
        strategy_version="seed-buy@v1",
    )
    accounts.record_fill(
        order_id=buy["order_id"], timestamp=signal_time + timedelta(minutes=1),
        quantity=10, price=100, fee=0, idempotency_key="seed-fill",
    )
    context = _context(snapshot, macd_hist=-0.2, position=10)
    features = dict(context.features)
    features.pop("bond_price", None)
    context = DecisionContext(**{
        **{field: getattr(context, field) for field in context.__dataclass_fields__},
        "features": features, "account_id": None, "account_state_snapshot": None,
    })
    engine = UnifiedExecutionEngine(StrategyRuntime(strategies, suites), NextBarExecutionModel(), accounts)
    next_time = context.bar_timestamp + timedelta(minutes=5)
    outcome = engine.process_bar(
        context, account_id=account["account_id"],
        future_bars=[ExecutionBar(
            next_time, 100, 101, 99, 100, 1000, volume_trusted=True,
            status_trusted=True, limits_trusted=True, limit_up=120, limit_down=80,
        )],
        participation_rate=1, slippage_bps=0, fee_rate=0,
    )
    assert outcome.decision.signal is SignalType.SELL
    assert outcome.order is not None and outcome.order["status"] == "filled"
    assert len(outcome.fills) == 1
    assert accounts.get_account(account["account_id"])["positions"] == []


def test_buy_confirmation_does_not_advance_while_hard_risk_gate_is_blocked(tmp_path):
    strategies, suites, snapshot = _approved_snapshot(tmp_path, buy_confirm_bars=2)
    runtime = StrategyRuntime(strategies, suites)
    first = _context(snapshot, bar_index=0)
    blocked_risk_state = {
        **first.risk_state, "portfolio_drawdown_pct": 20,
    }
    first = DecisionContext(**{
        **{field: getattr(first, field) for field in first.__dataclass_fields__},
        "risk_state": blocked_risk_state,
    })
    rejected = runtime.evaluate(first)
    assert rejected.signal is SignalType.BLOCKED
    assert rejected.reason_code == "RISK_LIMIT_BLOCKED"

    second_time = first.bar_timestamp + timedelta(minutes=5)
    second = _context(snapshot, timestamp=second_time, bar_index=1)
    confirming = runtime.evaluate(second)
    assert confirming.signal is SignalType.HOLD
    assert confirming.reason_code == "BUY_BAR_CONFIRMING"

    third = _context(
        snapshot, timestamp=second_time + timedelta(minutes=5), bar_index=2,
    )
    accepted = runtime.evaluate(third)
    assert accepted.signal is SignalType.BUY


def test_required_sell_exit_bypasses_unavailable_bar_state_storage(tmp_path):
    strategies, suites, snapshot = _approved_snapshot(tmp_path)

    class UnavailableStateRepository:
        def load(self, state):
            raise RuntimeError("state database unavailable")

        def save(self, state, *, expected_revision):
            raise RuntimeError("state database unavailable")

    runtime = StrategyRuntime(
        strategies, suites, bar_signal_states=UnavailableStateRepository(),
    )
    context = _context(snapshot, macd_hist=-0.2, position=10)
    result = runtime.evaluate(context)
    assert result.signal is SignalType.SELL
    assert result.reason_code == "SELL_RULE_MATCH"


def test_approved_strategy_parity_across_gap_expiry_entry_and_exit(tmp_path):
    from backend.strategy_v2.application.unified_engine import (
        HistoricalBacktestAdapter, RealtimePaperAdapter,
    )

    strategies, suites, snapshot = _approved_snapshot(tmp_path)
    start = datetime(2026, 3, 4, 10, 0, tzinfo=timezone.utc)

    def replay(mode):
        accounts = SQLitePaperAccountRepository(str(tmp_path / (mode + ".db")))
        aid = accounts.create_account(mode, 100000)["account_id"]
        engine = UnifiedExecutionEngine(StrategyRuntime(strategies, suites), NextBarExecutionModel(), accounts)
        process = (HistoricalBacktestAdapter(engine).process_bar if mode == "backtest"
                   else RealtimePaperAdapter(engine).process_completed_bar)
        events = []
        for i, (price, macd) in enumerate([(100, 1), (105, 0), (100, 1), (100, 0), (101, -1), (102, 0)]):
            timestamp = start + timedelta(minutes=5 * i)
            context = _context(snapshot, timestamp=timestamp, bar_index=i, macd_hist=macd)
            context = replace(context, execution_mode=mode, run_id=mode,
                              features={**context.features, "bond_price": price})
            bar = ExecutionBar(timestamp, price, price + 1, price - 1, price, 1000,
                               volume_trusted=True, status_trusted=True, limits_trusted=True,
                               limit_up=120, limit_down=80)
            outcome = process(context, account_id=aid, completed_bar=bar, order_quantity=20,
                              participation_rate=1, slippage_bps=5, fee_rate=0.0005, max_wait_bars=1)
            decision = outcome.decision
            state = accounts.get_account(aid)
            events.append({
                "signal": decision.signal, "reason": decision.reason_code,
                "truth": decision.evidence["truth"], "bindings": decision.strategy_bindings,
                "orders": [(o["order"]["status"], o["execution"].rejection_codes,
                            o["execution"].fills) for o in outcome.pending_orders],
                "cash": state["cash"], "frozen": state["frozen_cash"],
                "position": sum(p["quantity"] for p in state["positions"]),
            })
        assert [e["signal"] for e in events] == [
            SignalType.BUY, SignalType.HOLD, SignalType.BUY, SignalType.HOLD, SignalType.SELL, SignalType.HOLD,
        ]
        assert events[1]["orders"] == [("expired", ("ORDER_LIMIT_EXCEEDED",), ())]
        assert events[1]["cash"] == 100000 and events[1]["frozen"] == 0
        assert [e["position"] for e in events] == [0, 0, 0, 20, 20, 0]
        assert events[-1]["frozen"] == 0 and events[-1]["cash"] > 100000
        assert accounts.reconcile_account(aid)["balanced"]
        assert accounts.reconcile_fifo_lots(aid)["balanced"]
        return events, [a["realized_pnl"] for a in accounts.list_fill_lot_allocations(aid)]

    assert replay("backtest") == replay("paper")



def test_trusted_emergency_exit_bypasses_missing_or_stale_market_features():
    runtime = StrategyRuntime(object(), object())
    now = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)
    context = DecisionContext(
        run_id="emergency-run", snapshot_id="frozen-suite",
        symbol="123001", timeframe="5m", as_of=now,
        bar_timestamp=now, closed_bar=False, features={},
        position_quantity=100, risk_state={"stop_triggered": True},
    )
    result = runtime.evaluate(context)
    assert result.signal is SignalType.SELL
    assert result.reason_code == "RISK_EMERGENCY_EXIT_FEATURE_BYPASS"
    assert result.evidence["feature_snapshot_bypassed"] is True
