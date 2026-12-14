from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.strategy_v2.application.decision_runtime import (
    DecisionContext, SignalType, StrategyRuntime,
)
from backend.strategy_v2.application.execution_model import ExecutionBar, NextBarExecutionModel
from backend.strategy_v2.application.risk_review import RiskReviewService
from backend.strategy_v2.application.unified_engine import UnifiedExecutionEngine
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


def _expr_feature(key, op, value):
    return {"type": "operator", "op": op, "args": [
        {"type": "feature", "key": key}, {"type": "literal", "value": value},
    ]}


def _approved_snapshot(tmp_path):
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
        "metrics": {"ledger_balanced": True, "max_drawdown_pct": 2, "max_trade_loss_pct": 1},
        "execution_model": {"fill_rule": "next_executable_bar_only"},
    }
    report = RiskReviewService(suites, loader).review(suite["suite_id"], 1, backtest_report_id="bt-verified-1")
    assert report["status"] == "passed"
    approval = suites.approve(suite["suite_id"], 1, report["report_id"], "test-approver")
    snapshot = suites.create_snapshot(suite["suite_id"], 1, approval["approval_id"])
    return strategies, suites, snapshot


def _context(snapshot, *, macd_hist=0.2, position=0):
    timestamp = datetime(2026, 3, 4, 10, 0, tzinfo=timezone.utc)
    return DecisionContext(
        run_id="paper-run-1", snapshot_id=snapshot["snapshot_id"],
        symbol="123001", timeframe="5m", as_of=timestamp,
        bar_timestamp=timestamp, closed_bar=True,
        features={
            "bond_rating": "AA", "macd_hist": macd_hist,
            "is_suspended": False, "is_redeem_risk": False,
            "bond_amount": 2_000_000, "remaining_years": 2.0,
            "__meta__": {"closed_bar": True, "fresh": True, "validity": "valid",
                         "warmup_complete": True, "source": "test-fixture",
                         "source_revision": "test-v1", "price_basis": "raw",
                         "timeframe": "5m", "bar_timestamp": timestamp.isoformat(),
                         "as_of": timestamp.isoformat(),
                         "feature_validity": {"bond_rating": True, "macd_hist": True,
                           "is_suspended": True, "is_redeem_risk": True,
                           "bond_amount": True, "remaining_years": True}},
        },
        position_quantity=position, available_cash=10000,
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
    assert result.execution is not None and result.execution.fills[0].timestamp > context.bar_timestamp
    assert result.order is not None and result.order["status"] == "filled"
    assert result.fills[0]["timestamp"] == next_time.isoformat()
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
