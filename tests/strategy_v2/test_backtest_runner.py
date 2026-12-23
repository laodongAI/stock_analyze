from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.application.backtest_runner import BacktestRunner, _group_contexts_by_timestamp
from backend.strategy_v2.application.risk_review import RiskReviewService
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from backend.strategy_v2.indicators.feature_specs import FeatureSpec, build_all_feature_specs
from backend.strategy_v2.application.decision_runtime import DecisionContext, DecisionResult, SignalType, StrategyRuntime
from backend.strategy_v2.application.execution_model import ExecutionBar, NextBarExecutionModel
from backend.strategy_v2.application.unified_engine import UnifiedExecutionEngine
from backend.strategy_v2.application.native_review import V2NativeReviewContextBuilder


def _comparison(key, operator, value):
    return {"type": "operator", "op": operator, "args": [
        {"type": "feature", "key": key}, {"type": "literal", "value": value},
    ]}


def _batch_context(symbol, timestamp, run_id="batch-run", snapshot_id="batch-snapshot"):
    return DecisionContext(
        run_id=run_id, snapshot_id=snapshot_id, symbol=symbol,
        timeframe="5m", as_of=timestamp, bar_timestamp=timestamp,
        closed_bar=True, features={}, execution_mode="backtest",
    )


def test_runner_groups_equal_timestamps_and_preserves_deterministic_symbol_order():
    first = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    second = first + timedelta(minutes=5)
    contexts = (
        _batch_context("123002", second),
        _batch_context("123002", first),
        _batch_context("123001", first),
    )

    batches = _group_contexts_by_timestamp(contexts)

    assert [batch.timestamp for batch in batches] == [first, second]
    assert [[item.symbol for item in batch.contexts] for batch in batches] == [
        ["123001", "123002"], ["123002"],
    ]
    flattened = tuple(item for batch in batches for item in batch.contexts)
    assert [(item.bar_timestamp, item.symbol) for item in flattened] == [
        (first, "123001"), (first, "123002"), (second, "123002"),
    ]


def test_runner_timestamp_grouping_rejects_duplicate_symbol_bar_identity():
    timestamp = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="duplicate symbol/bar timestamp"):
        _group_contexts_by_timestamp((
            _batch_context("123001", timestamp),
            _batch_context("123001", timestamp),
        ))


def test_runner_still_rejects_multi_symbol_execution_before_account_creation(tmp_path):
    path = str(tmp_path / "multi-symbol-guard.db")
    strategies, suites, reports, accounts, _ = _setup(path)
    runner = BacktestRunner(suites, accounts, reports, StrategyRuntime(strategies, suites))
    timestamp = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    contexts = (
        _batch_context("123001", timestamp, "guard-run", "not-loaded-yet"),
        _batch_context("123002", timestamp, "guard-run", "not-loaded-yet"),
    )

    with pytest.raises(ValueError, match="仅支持单一可转债标的"):
        runner.run(
            run_id="guard-run", snapshot_id="not-loaded-yet",
            account_name="guard-test", starting_cash=100000,
            contexts=contexts, future_bars_by_timestamp={},
        )


def _setup(path):
    strategies = SQLiteStrategyRepository(path)
    strategies._now = lambda: "2026-02-28T00:00:00+00:00"
    suites = SQLiteSuiteRepository(path)
    suites._now = lambda: "2026-03-01T00:00:00+00:00"
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    expressions = {
        "selection": _comparison("bond_rating", "EQ", "AA"),
        "buy": _comparison("macd_hist", "GT", 0),
        "sell": _comparison("macd_hist", "LT", 0),
        "risk": {"type": "operator", "op": "AND", "args": [
            _comparison("is_suspended", "EQ", False),
            _comparison("is_redeem_risk", "EQ", False),
            _comparison("bond_amount", "GT", 1000000),
            _comparison("remaining_years", "GT", 0.5),
        ]},
    }
    bindings = {}
    for kind, expression in expressions.items():
        validation = checker.validate(expression).as_dict()
        metadata = {"validation": validation}
        if kind == "selection":
            metadata["selection_config"] = {"target_count": 10}
        if kind == "risk":
            metadata["risk_policy"] = {
                "max_trade_loss_pct": 2, "stop_loss_pct": 1.5, "max_single_bond_position_pct": 20,
                "max_total_position_pct": 70, "max_portfolio_drawdown_pct": 8,
            }
        version = strategies.create_asset(name=kind, strategy_type=kind,
            expression=expression, validation=validation, metadata=metadata)
        bindings[kind] = {"asset_id": version["asset_id"], "version": 1,
                          "content_hash": version["content_hash"]}
    suite = suites.create_suite("backtest suite", bindings)
    reports = BacktestReportRepository(path)
    accounts = SQLitePaperAccountRepository(path)
    return strategies, suites, reports, accounts, suite


@pytest.mark.parametrize("trusted, first_close", [(True, 100), (False, 100), (True, 110)])
def test_backtest_runner_produces_oos_hash_addressed_report(tmp_path, trusted, first_close):
    path = str(tmp_path / "strategy-v2.db")
    strategies, suites, reports, accounts, suite = _setup(path)
    loader = lambda report_id: {
        "status": "passed", "suite_hash": suite["content_hash"], "out_of_sample": True,
        "data_provenance": {"read_only": True, "point_in_time": True, "preflight": {"ready": True}},
        "suite_version_created_at": suites.get_version(suite["suite_id"], 1)["created_at"],
        "out_of_sample_start": "2026-04-01T00:00:00+00:00",
        "window_start": "2026-04-01T00:00:00+00:00",
        "window_end": "2026-04-02T00:00:00+00:00", "window_type": "out_of_sample",
        "sample_count": 120, "report_hash": "b" * 64,
        "account_state_evidence_schema_version": 1,
        "metrics": {
            "ledger_balanced": True, "max_drawdown_pct": 1, "max_trade_loss_pct": 1,
            "account_state_snapshot_count": 120, "account_state_snapshot_ready_count": 120,
            "account_state_snapshot_degraded_count": 0,
            "account_equity_curve_snapshot_count": 120,
            "account_equity_curve_ready_count": 120, "account_equity_curve_ready": True,
            "account_equity_curve_revision": "a" * 64,
            "fifo_lots_balanced": True, "fifo_reconciliation": {"balanced": True},
        },
        "execution_model": {"fill_rule": "next_executable_bar_only"},
    }
    risk_report = RiskReviewService(suites, loader).review(suite["suite_id"], 1, backtest_report_id="seed")
    approval = suites.approve(suite["suite_id"], 1, risk_report["report_id"], "tester")
    snapshot = suites.create_snapshot(suite["suite_id"], 1, approval["approval_id"])

    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    contexts = []
    future = {}
    future_by_symbol = {}
    for i in range(100):
        timestamp = start + timedelta(minutes=5 * i)
        features = {
            "bond_rating": "AA", "macd_hist": 1.0 if i < 50 else -1.0,
            "is_suspended": False, "is_redeem_risk": False,
            "bond_amount": 2_000_000, "remaining_years": 2.0, "bond_price": 100 + (2 if i >= 50 else 0),
            "__market_bar__": {
                "schema_version": 1, "timestamp": timestamp.isoformat(),
                "as_of": timestamp.isoformat(), "timeframe": "5m",
                "open": 100 + (2 if i >= 50 else 0),
                "high": 103 + (2 if i >= 50 else 0),
                "low": 99 + (2 if i >= 50 else 0),
                "close": 100 + (2 if i >= 50 else 0), "volume": 1000,
                "volume_unit": "手", "volume_source": "test-fixture",
                "volume_mode": "per_bar", "volume_period": "5",
                "volume_trusted": True, "is_closed": True,
                "source": "test-fixture", "source_revision": "test-v1",
                "price_basis": "raw", "indicator_implementation": "v2-indicators-1",
            },
            "__meta__": {"closed_bar": True, "fresh": True, "validity": "valid",
                         "warmup_complete": True, "source": "test-fixture",
                         "source_revision": "test-v1", "price_basis": "raw",
                         "timeframe": "5m", "bar_timestamp": timestamp.isoformat(),
                         "as_of": timestamp.isoformat(),
                         "feature_validity": {"bond_rating": True, "macd_hist": True,
                           "is_suspended": True, "is_redeem_risk": True,
                           "bond_amount": True, "remaining_years": True}},
        }
        meta = features["__meta__"]
        meta["feature_fresh"] = dict(meta["feature_validity"])
        meta["feature_warmup_complete"] = dict(meta["feature_validity"])
        contexts.append(DecisionContext(
            run_id="backtest-1", snapshot_id=snapshot["snapshot_id"], symbol="123001",
            timeframe="5m", as_of=timestamp, bar_timestamp=timestamp, closed_bar=True,
            features=features, available_cash=100000,
            risk_state={"estimated_loss_pct": 1, "single_bond_position_pct": 0,
                        "total_position_pct": 0, "portfolio_drawdown_pct": 0, "order_quantity": 10},
            execution_mode="backtest",
        ))
        if i < 99:
            next_time = timestamp + timedelta(minutes=5)
            next_bar = ExecutionBar(next_time, 100 + (2 if i >= 50 else 0),
                111, 99, first_close if i == 0 else 100, 1000, volume_trusted=True,
                status_trusted=trusted or i > 0, limits_trusted=True, limit_up=120, limit_down=80)
            future[timestamp] = [next_bar]
            future_by_symbol[("123001", timestamp)] = [next_bar]
    runner = BacktestRunner(suites, accounts, reports, StrategyRuntime(strategies, suites))
    result = runner.run(
        run_id="backtest-1", snapshot_id=snapshot["snapshot_id"], account_name="oos-test",
        starting_cash=100000, contexts=contexts, future_bars_by_timestamp=future,
        future_bars_by_symbol_timestamp=future_by_symbol,
        window_type="out_of_sample", out_of_sample_start=start,
        data_provenance={"read_only": True, "point_in_time": True, "preflight": {"ready": True}},
        participation_rate=1, slippage_bps=0, fee_rate=0,
    )
    saved = runner.runs.list_decision_evidence("backtest-1")[0]["payload"]
    assert saved["buy_sizing"] == result.decisions[0]["buy_sizing"]
    assert saved["buy_sizing"]["max_quantity"] == 200
    assert saved["order"]["quantity"] == 200
    if not trusted or first_close > 100:
        code = "STATUS_UNTRUSTED" if not trusted else "ORDER_LIMIT_EXCEEDED"
        detail = result.report["decisions"][0]["execution"]
        assert detail == {"status": "blocked", "reason_code": "NO_EXECUTABLE_LIQUIDITY",
                          "rejection_codes": [code]}
        assert saved["execution"] == detail and not saved["fills"]
        assert saved["decision"]["signal"] == "BUY"
        return
    assert result.report["status"] == "passed", result.report["blockers"]
    assert result.report["out_of_sample"] is True
    assert result.report["sample_count"] == 100
    assert result.report["metrics"]["ledger_balanced"] is True
    assert result.report["account_state_evidence_schema_version"] == 1
    assert result.report["metrics"]["account_state_snapshot_count"] == 100
    assert result.report["metrics"]["account_state_snapshot_ready_count"] == 100
    assert result.report["metrics"]["account_equity_curve_ready"] is True
    assert result.report["metrics"]["fifo_lots_balanced"] is True
    assert result.report["decisions"]
    assert result.report["equity_curve"]
    assert result.report["fills"]
    assert result.report["trade_reconstruction"]["method"] == "FIFO"
    assert result.report["trade_reconstruction"]["summary"]["closed_trade_lots"] >= 1
    assert result.report["trade_reconstruction"]["market_bars_complete"] is True
    assert result.report["trade_reconstruction"]["market_bar_count"] == 100
    assert result.report["market_bar_manifest"]["complete"] is True
    assert result.report["trade_reconstruction"]["closed_trade_lots"][0]["max_gain"] is not None
    assert result.report["orders"]
    assert result.report["execution_events"]
    assert len(result.report["decision_evidence_manifest"]) == 100
    assert result.report["ledger_reconciliation"]["balanced"] is True
    stored_evidence = runner.runs.list_decision_evidence("backtest-1")
    assert len(stored_evidence) == 100
    first_evidence = stored_evidence[0]["payload"]
    assert first_evidence["feature_snapshot"]["macd_hist"] == 1.0
    assert first_evidence["decision"]["signal"] == "BUY"
    assert first_evidence["strategy_bindings"]["buy"]["version"] == 1
    binding_kinds = {"selection", "buy", "sell", "risk"}
    canonical_bindings = {
        tuple(sorted((kind, item["asset_id"], item["version"], item["content_hash"])
                     for kind, item in record["payload"]["strategy_bindings"].items()))
        for record in stored_evidence
    }
    assert len(canonical_bindings) == 1
    assert set(first_evidence["strategy_bindings"]) == binding_kinds
    assert all(
        record["payload"]["run_id"] == "backtest-1"
        and record["payload"]["snapshot_id"] == snapshot["snapshot_id"]
        for record in stored_evidence
    )
    assert all(fill["execution_sequence"] is not None for fill in result.report["fills"])
    assert len({fill["execution_sequence"] for fill in result.report["fills"]}) == len(result.report["fills"])
    native_events = [
        {**event, "snapshot_id": snapshot["snapshot_id"],
         "occurred_at": event["created_at"]}
        for event in runner.runs.list_events("backtest-1")
    ]
    native_context = V2NativeReviewContextBuilder().build(
        evidence_records=stored_evidence,
        trade_reconstruction=result.report["trade_reconstruction"],
        events=native_events,
        run_id="backtest-1", snapshot_id=snapshot["snapshot_id"],
    )
    assert native_context.run_id == "backtest-1"
    assert native_context.snapshot_id == snapshot["snapshot_id"]
    assert set(native_context.strategy_version_refs) == binding_kinds
    assert native_context.market_bar_complete is True
    assert native_context.market_bar_count == 100
    assert all(
        trade["run_id"] == "backtest-1"
        and trade["snapshot_id"] == snapshot["snapshot_id"]
        for trade in native_context.trades
    )
    assert all(
        lot["run_id"] == "backtest-1"
        and lot["snapshot_id"] == snapshot["snapshot_id"]
        for lot in native_context.open_lots
    )
    persisted = reports.get_report(result.report["report_id"])
    assert persisted is not None
    assert persisted["report_hash"] == result.report["report_hash"]
    run_record = runner.runs.get_run("backtest-1")
    assert run_record["status"] == "completed"
    assert run_record["snapshot_id"] == snapshot["snapshot_id"]
    assert run_record["report_id"] == result.report["report_id"]
    expected_run_events = ["RUN_CREATED", "RUN_RUNNING"]
    for _ in range(100):
        expected_run_events.extend([
            "DECISION_EVIDENCE_RECORDED",
            "DECISION_EVALUATED",
            "MONITOR_POOL_MEMBERSHIP_OBSERVED",
        ])
    expected_run_events.append("RUN_COMPLETED")
    assert [event["event_type"] for event in runner.runs.list_events("backtest-1")] == expected_run_events
    reviewed = RiskReviewService(suites, reports.get_report).review(
        suite["suite_id"], 1, backtest_report_id=result.report["report_id"])
    assert reviewed["status"] == "passed"


def test_runner_derives_stop_trigger_from_paper_position_not_context_risk(tmp_path):
    path = str(tmp_path / "stop-loss.db")
    strategies, suites, reports, accounts, suite = _setup(path)
    loader = lambda report_id: {
        "status": "passed", "suite_hash": suite["content_hash"], "out_of_sample": True,
        "data_provenance": {"read_only": True, "point_in_time": True, "preflight": {"ready": True}},
        "suite_version_created_at": suites.get_version(suite["suite_id"], 1)["created_at"],
        "out_of_sample_start": "2026-04-01T00:00:00+00:00",
        "window_start": "2026-04-01T00:00:00+00:00",
        "window_end": "2026-04-02T00:00:00+00:00", "window_type": "out_of_sample",
        "sample_count": 120, "report_hash": "c" * 64,
        "account_state_evidence_schema_version": 1,
        "metrics": {
            "ledger_balanced": True, "max_drawdown_pct": 1, "max_trade_loss_pct": 1,
            "account_state_snapshot_count": 120, "account_state_snapshot_ready_count": 120,
            "account_state_snapshot_degraded_count": 0,
            "account_equity_curve_snapshot_count": 120,
            "account_equity_curve_ready_count": 120, "account_equity_curve_ready": True,
            "account_equity_curve_revision": "a" * 64,
            "fifo_lots_balanced": True, "fifo_reconciliation": {"balanced": True},
        },
        "execution_model": {"fill_rule": "next_executable_bar_only"},
    }
    report = RiskReviewService(suites, loader).review(
        suite["suite_id"], 1, backtest_report_id="seed-stop")
    approval = suites.approve(suite["suite_id"], 1, report["report_id"], "tester")
    snapshot = suites.create_snapshot(suite["suite_id"], 1, approval["approval_id"])
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)

    def context(index, price):
        timestamp = start + timedelta(minutes=5 * index)
        features = {
            "bond_rating": "AA", "macd_hist": 1.0, "is_suspended": False,
            "is_redeem_risk": False, "bond_amount": 2_000_000,
            "remaining_years": 2.0, "bond_price": price,
            "__market_bar__": {
                "schema_version": 1, "timestamp": timestamp.isoformat(),
                "as_of": timestamp.isoformat(), "timeframe": "5m",
                "open": price, "high": price + 1, "low": price - 1,
                "close": price, "volume": 1000, "volume_unit": "手",
                "volume_source": "test-fixture", "volume_mode": "per_bar",
                "volume_period": "5", "volume_trusted": True, "is_closed": True,
                "source": "test-fixture", "source_revision": "stop-test-v1",
                "price_basis": "raw", "indicator_implementation": "v2-indicators-1",
            },
            "__meta__": {
                "closed_bar": True, "fresh": True, "validity": "valid",
                "warmup_complete": True, "source": "test-fixture",
                "source_revision": "stop-test-v1", "price_basis": "raw",
                "timeframe": "5m", "bar_timestamp": timestamp.isoformat(),
                "as_of": timestamp.isoformat(),
                "feature_validity": {"bond_rating": True, "macd_hist": True,
                    "is_suspended": True, "is_redeem_risk": True,
                    "bond_amount": True, "remaining_years": True},
            },
        }
        meta = features["__meta__"]
        meta["feature_fresh"] = dict(meta["feature_validity"])
        meta["feature_warmup_complete"] = dict(meta["feature_validity"])
        return DecisionContext(
            run_id="stop-run", snapshot_id=snapshot["snapshot_id"], symbol="123001",
            timeframe="5m", as_of=timestamp, bar_timestamp=timestamp, closed_bar=True,
            features=features, risk_state={
                "estimated_loss_pct": 99, "single_bond_position_pct": 99,
                "total_position_pct": 99, "portfolio_drawdown_pct": 99,
            }, execution_mode="backtest",
        )

    contexts = [context(0, 100.0), context(1, 98.4), context(2, 98.3)]
    future = {
        start: [ExecutionBar(start + timedelta(minutes=5), 100, 101, 99, 100, 1000,
            volume_trusted=True, status_trusted=True, limits_trusted=True,
            limit_up=120, limit_down=80)],
        start + timedelta(minutes=5): [ExecutionBar(start + timedelta(minutes=10),
            98.4, 99, 98, 98.3, 1000, volume_trusted=True, status_trusted=True,
            limits_trusted=True, limit_up=120, limit_down=80)],
    }
    runner = BacktestRunner(suites, accounts, reports, StrategyRuntime(strategies, suites))
    result = runner.run(
        run_id="stop-run", snapshot_id=snapshot["snapshot_id"], account_name="stop-test",
        starting_cash=100000, contexts=contexts, future_bars_by_timestamp=future,
        order_sizer=lambda _: 10, participation_rate=1, slippage_bps=0, fee_rate=0,
    )
    assert result.decisions[0]["signal"] == "BUY"
    assert result.decisions[1]["signal"] == "SELL"
    assert result.decisions[1]["reason_code"] == "MAX_TRADE_LOSS_EXIT"
    assert result.account["positions"] == []
    assert accounts.reconcile_account(result.account["account_id"])["balanced"] is True


def test_realized_trade_loss_includes_open_positions_marked_at_window_end():
    fills = [{
        "symbol": "123001", "side": "BUY", "quantity": 100,
        "price": 100.0, "fee": 0.0,
    }]
    loss = BacktestRunner._max_realized_trade_loss(fills, {"123001": 97.5})
    assert loss == 2.5


def test_default_order_sizing_obeys_position_risk_cash_and_cb_lot_caps():
    risk_policy = {
        "max_trade_loss_pct": 2.0, "stop_loss_pct": 1.5,
        "max_single_bond_position_pct": 20.0, "max_total_position_pct": 70.0,
    }
    quantity = BacktestRunner._buy_sizing(
        account_state={"cash": 100000.0, "frozen_cash": 0.0},
        current_position=None, equity=100000.0, market_value=0.0,
        current_mark=100.0,
        risk_policy=risk_policy, fee_rate=0.0005, slippage_bps=5,
    )
    assert quantity["max_quantity"] == 190  # signal price plus slippage, rounded to lots

    cash_limited = BacktestRunner._buy_sizing(
        account_state={"cash": 950.0, "frozen_cash": 0.0},
        current_position=None, equity=100000.0, market_value=0.0,
        current_mark=100.0, risk_policy=risk_policy,
        fee_rate=0.0005, slippage_bps=0,
    )
    assert cash_limited["max_quantity"] == 0  # insufficient for one 10-bond lot including fees


def test_default_order_sizing_allows_staged_addons_only_within_remaining_position_cap():
    sized = BacktestRunner._buy_sizing(
        account_state={"cash": 90000.0, "frozen_cash": 0.0},
        current_position={"quantity": 100, "average_price": 100.0},
        equity=100000.0, market_value=10000.0, current_mark=100.0,
        risk_policy={
            "max_trade_loss_pct": 2.0, "stop_loss_pct": 1.5,
            "max_single_bond_position_pct": 30.0, "max_total_position_pct": 70.0,
        },
        fee_rate=0.0005, slippage_bps=5,
    )
    assert sized["max_quantity"] > 0
    assert sized["quantity_caps"]["single_bond"] < 300
    assert sized["quantity_caps"]["portfolio"] > 0


def test_risk_review_blocks_backtest_without_account_state_equity_or_fifo_evidence(tmp_path):
    _, suites, _, _, suite = _setup(str(tmp_path / "risk-review-evidence.db"))
    loader = lambda report_id: {
        "status": "passed", "suite_hash": suite["content_hash"], "out_of_sample": True,
        "data_provenance": {"read_only": True, "point_in_time": True, "preflight": {"ready": True}},
        "suite_version_created_at": suites.get_version(suite["suite_id"], 1)["created_at"],
        "out_of_sample_start": "2026-04-01T00:00:00+00:00",
        "window_start": "2026-04-01T00:00:00+00:00",
        "window_end": "2026-04-02T00:00:00+00:00", "window_type": "out_of_sample",
        "sample_count": 120, "report_hash": "d" * 64,
        "metrics": {"ledger_balanced": True, "max_drawdown_pct": 1, "max_trade_loss_pct": 1},
        "execution_model": {"fill_rule": "next_executable_bar_only"},
    }
    reviewed = RiskReviewService(suites, loader).review(
        suite["suite_id"], 1, backtest_report_id="legacy-report",
    )
    assert reviewed["status"] == "blocked"
    assert "BACKTEST_ACCOUNT_STATE_EVIDENCE_SCHEMA" in reviewed["blockers"]
    assert "BACKTEST_ACCOUNT_STATE_SNAPSHOTS" in reviewed["blockers"]
    assert "BACKTEST_ACCOUNT_EQUITY_CURVE" in reviewed["blockers"]
    assert "BACKTEST_FIFO_LOT_RECONCILIATION" in reviewed["blockers"]


@pytest.mark.parametrize("change, expected", [
    ({}, 900),  # 2% stop + 10 bps round-trip fees + 10 bps slippage
    ({"account_state": {"cash": 100000, "frozen_cash": 98000}}, 10),
    ({"market_value": 98500}, 10),
    ({"current_mark": float("inf")}, 0), ({"slippage_bps": False}, 0),
    ({"fee_rate": -0.1}, 0), ({"account_state": {"cash": 100000}}, 0),
])
def test_sizing_includes_costs_and_unavailable_inputs(change, expected):
    params = dict(account_state={"cash": 100000, "frozen_cash": 0}, current_position=None,
                  equity=100000, market_value=0, current_mark=100, fee_rate=0.0005,
                  slippage_bps=5, risk_policy={"max_trade_loss_pct": 2, "stop_loss_pct": 2,
                      "max_single_bond_position_pct": 100, "max_total_position_pct": 100})
    result = BacktestRunner._buy_sizing(**{**params, **change})
    assert result["max_quantity"] == expected
    if not expected:
        assert result["status"] == "DATA_UNAVAILABLE"
    else:
        assert result["quantity_caps"]["stop_risk"] == 900
        assert float(result["risk_per_bond"]) == pytest.approx(2.2)


def test_portfolio_capacity_deducts_pending_buys_without_discounting_equity():
    sized = BacktestRunner._buy_sizing(
        account_state={"cash": 80000, "frozen_cash": 29000}, current_position=None,
        equity=100000, market_value=20000, current_mark=100, fee_rate=0, slippage_bps=0,
        risk_policy={"max_trade_loss_pct": 2, "stop_loss_pct": 2,
                     "max_single_bond_position_pct": 40, "max_total_position_pct": 50})
    assert sized["quantity_caps"] == {"stop_risk": 1000, "single_bond": 400, "portfolio": 10, "cash": 510}
    assert sized["max_quantity"] == 10
    assert sized["pending_cash"] == "29000"


class _DeterministicBatchRuntime:
    def evaluate(self, context):
        return DecisionResult(
            signal=SignalType.HOLD,
            reason_code="BATCH_TEST",
            reason="deterministic test decision",
            run_id=context.run_id,
            snapshot_id=context.snapshot_id,
            symbol=context.symbol,
            timeframe=context.timeframe,
            bar_timestamp=context.bar_timestamp,
            strategy_bindings={},
            evidence={"symbol": context.symbol},
        )


def test_engine_evaluate_batch_is_deterministic_and_matches_single_context_evaluation():
    timestamp = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    contexts = (
        _batch_context("123002", timestamp),
        _batch_context("123001", timestamp),
    )
    engine = UnifiedExecutionEngine(
        _DeterministicBatchRuntime(), NextBarExecutionModel(), accounts=None,
    )

    batch_results = engine.evaluate_batch(contexts)
    scalar_context, scalar_decision = engine.evaluate_context(contexts[1])

    assert [item[0].symbol for item in batch_results] == ["123001", "123002"]
    assert batch_results[0] == (scalar_context, scalar_decision)
    assert batch_results[0][1].signal is SignalType.HOLD
    assert batch_results[1][1].evidence == {"symbol": "123002"}


def test_engine_evaluate_batch_rejects_mixed_timestamp_or_duplicate_symbol():
    timestamp = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    later = timestamp + timedelta(minutes=5)
    engine = UnifiedExecutionEngine(
        _DeterministicBatchRuntime(), NextBarExecutionModel(), accounts=None,
    )

    with pytest.raises(ValueError, match="one bar timestamp"):
        engine.evaluate_batch((
            _batch_context("123001", timestamp),
            _batch_context("123002", later),
        ))
    with pytest.raises(ValueError, match="duplicate symbol/bar identity"):
        engine.evaluate_batch((
            _batch_context("123001", timestamp),
            _batch_context("123001", timestamp),
        ))


def test_feature_specs_allow_zero_warmup_only_for_explicit_source_fields():
    specs = {spec.feature_id: spec for spec in build_all_feature_specs()}
    assert specs["open_5m"].warmup_bars == 0
    assert specs["open_5m"].warmup_required is False
    assert specs["volume_5m"].warmup_bars == 0
    assert specs["volume_5m"].warmup_required is False
    assert specs["macd_hist_5m"].warmup_bars > 0
    assert specs["macd_hist_5m"].warmup_required is True


def test_feature_spec_rejects_negative_or_non_integer_warmup():
    spec = next(item for item in build_all_feature_specs() if item.feature_id == "open_5m")
    values = {field: getattr(spec, field) for field in spec.__dataclass_fields__}
    values["warmup_bars"] = -1
    with pytest.raises(ValueError, match="non-negative integer"):
        FeatureSpec(**values)
    values["warmup_bars"] = True
    with pytest.raises(ValueError, match="non-negative integer"):
        FeatureSpec(**values)


def test_feature_spec_rejects_zero_warmup_for_computed_features():
    spec = next(item for item in build_all_feature_specs() if item.feature_id == "macd_hist_5m")
    values = {field: getattr(spec, field) for field in spec.__dataclass_fields__}
    values["warmup_bars"] = 0
    with pytest.raises(ValueError, match="requires positive warmup"):
        FeatureSpec(**values)


def test_buy_sizing_returns_unavailable_for_invalid_position_and_account_shape():
    policy = {
        "max_trade_loss_pct": 2, "stop_loss_pct": 1.5,
        "max_single_bond_position_pct": 30, "max_total_position_pct": 70,
    }
    base = dict(
        account_state={"cash": 90000, "frozen_cash": 0}, current_position=None,
        equity=100000, market_value=0, current_mark=100, risk_policy=policy,
        fee_rate=0.0005, slippage_bps=5,
    )
    assert BacktestRunner._buy_sizing(**{**base, "account_state": None})["status"] == "DATA_UNAVAILABLE"
    assert BacktestRunner._buy_sizing(**{**base, "current_position": {"quantity": 0, "average_price": 100}})["status"] == "DATA_UNAVAILABLE"
    assert BacktestRunner._buy_sizing(**{**base, "current_position": {"quantity": 100, "average_price": float("nan")}})["status"] == "DATA_UNAVAILABLE"


def test_buy_sizing_uses_decimal_inputs_for_existing_position_and_frozen_cash():
    sized = BacktestRunner._buy_sizing(
        account_state={"cash": 90000.0, "frozen_cash": 1000.0},
        current_position={"quantity": 100, "average_price": 100.0},
        equity=100000.0, market_value=10000.0, current_mark=100.0,
        risk_policy={
            "max_trade_loss_pct": 2.0, "stop_loss_pct": 1.5,
            "max_single_bond_position_pct": 30.0, "max_total_position_pct": 70.0,
        },
        fee_rate=0.0005, slippage_bps=5,
    )
    assert sized["max_quantity"] > 0
    assert sized["quantity_caps"]["single_bond"] < 200
    assert sized["quantity_caps"]["cash"] == 880
