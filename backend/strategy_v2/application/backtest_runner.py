"""Reproducible backtest runner over the shared decision and execution engine."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from typing import Callable, Mapping, Sequence

from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.application.execution_model import ExecutionBar, NextBarExecutionModel
from backend.strategy_v2.application.unified_engine import UnifiedExecutionEngine
from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from backend.strategy_v2.application.decision_runtime import StrategyRuntime


OrderSizer = Callable[[DecisionContext], int | None]


@dataclass(frozen=True, slots=True)
class BacktestRunResult:
    report: Mapping
    account: Mapping
    decisions: tuple[Mapping, ...]


class BacktestRunner:
    def __init__(self, suites: SQLiteSuiteRepository, accounts: SQLitePaperAccountRepository,
                 reports: BacktestReportRepository, runtime: StrategyRuntime | None = None) -> None:
        self.suites = suites
        self.accounts = accounts
        self.reports = reports
        self.engine = UnifiedExecutionEngine(
            runtime or StrategyRuntime(
                __import__("backend.strategy_v2.infrastructure.strategy_repository",
                           fromlist=["SQLiteStrategyRepository"]).SQLiteStrategyRepository(accounts.database_path),
                suites,
            ),
            NextBarExecutionModel(), accounts,
        )

    def run(self, *, run_id: str, snapshot_id: str, account_name: str,
            starting_cash: float, contexts: Sequence[DecisionContext],
            future_bars_by_timestamp: Mapping[datetime, Sequence[ExecutionBar]],
            order_sizer: OrderSizer | None = None, window_type: str = "in_sample",
            out_of_sample_start: datetime | None = None,
            participation_rate: float = 0.05, slippage_bps: float = 5.0,
            fee_rate: float = 0.0005) -> BacktestRunResult:
        if window_type not in {"in_sample", "out_of_sample"}:
            raise ValueError("window_type must be in_sample or out_of_sample")
        if not contexts:
            raise ValueError("backtest contexts cannot be empty")
        if any(context.run_id != run_id or context.snapshot_id != snapshot_id for context in contexts):
            raise ValueError("all contexts must bind to the same run_id and suite snapshot")
        ordered = tuple(sorted(contexts, key=lambda item: (item.bar_timestamp, item.symbol)))
        seen: set[tuple[str, datetime]] = set()
        for context in ordered:
            key = (context.symbol, context.bar_timestamp)
            if key in seen:
                raise ValueError("duplicate symbol/bar timestamp in backtest contexts")
            seen.add(key)
        snapshot = self.suites.get_snapshot(snapshot_id)
        if window_type == "out_of_sample":
            if out_of_sample_start is None or out_of_sample_start.tzinfo is None:
                raise ValueError("out-of-sample run requires timezone-aware out_of_sample_start")
            if any(context.bar_timestamp < out_of_sample_start for context in ordered):
                raise ValueError("out-of-sample contexts include bars before the declared OOS window")
        elif out_of_sample_start is not None:
            raise ValueError("in-sample run must not set out_of_sample_start")

        account = self.accounts.create_account(account_name, starting_cash)
        last_prices: dict[str, float] = {}
        equity_curve: list[float] = []
        decisions: list[Mapping] = []
        for context in ordered:
            if context.symbol in context.features:
                pass
            price = context.features.get("bond_price")
            if isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(float(price)) and price > 0:
                last_prices[context.symbol] = float(price)
            future_bars = future_bars_by_timestamp.get(context.bar_timestamp, ())
            quantity = order_sizer(context) if order_sizer else context.risk_state.get("order_quantity")
            outcome = self.engine.process_bar(
                context, account_id=account["account_id"], future_bars=future_bars,
                order_quantity=int(quantity) if isinstance(quantity, (int, float)) and not isinstance(quantity, bool) and quantity > 0 else None,
                participation_rate=participation_rate, slippage_bps=slippage_bps, fee_rate=fee_rate,
            )
            decisions.append({
                "symbol": context.symbol, "bar_timestamp": context.bar_timestamp.isoformat(),
                "signal": outcome.decision.signal.value, "reason_code": outcome.decision.reason_code,
                "order_id": outcome.order.get("order_id") if outcome.order else None,
                "fill_count": len(outcome.fills),
            })
            state = self.accounts.get_account(account["account_id"])
            market_value = sum(
                position["quantity"] * last_prices.get(position["symbol"], 0.0)
                for position in state["positions"]
            )
            equity_curve.append(float(state["cash"]) + market_value)

        final_account = self.accounts.get_account(account["account_id"])
        reconciliation = self.accounts.reconcile_account(account["account_id"])
        fills = self.accounts.list_account_fills(account["account_id"])
        fees = sum(float(fill["fee"]) for fill in fills)
        max_trade_loss = self._max_realized_trade_loss(fills)
        peak = float(starting_cash)
        max_drawdown = 0.0
        for equity in equity_curve:
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - equity) / peak * 100.0)
        final_market_value = sum(
            position["quantity"] * last_prices.get(position["symbol"], 0.0)
            for position in final_account["positions"]
        )
        final_equity = float(final_account["cash"]) + final_market_value
        total_return = (final_equity / starting_cash - 1.0) * 100.0
        risk_policy = snapshot["dependencies"].get("risk", {}).get("metadata", {}).get("risk_policy", {})
        blockers = []
        if not reconciliation["balanced"]:
            blockers.append("LEDGER_NOT_BALANCED")
        if window_type != "out_of_sample":
            blockers.append("OUT_OF_SAMPLE_REQUIRED")
        if len(ordered) < 100:
            blockers.append("SAMPLE_SIZE_TOO_SMALL")
        max_dd_limit = risk_policy.get("max_portfolio_drawdown_pct")
        if not isinstance(max_dd_limit, (int, float)) or max_drawdown > float(max_dd_limit):
            blockers.append("MAX_DRAWDOWN_LIMIT_EXCEEDED")
        trade_loss_limit = risk_policy.get("max_trade_loss_pct")
        if not isinstance(trade_loss_limit, (int, float)) or max_trade_loss > float(trade_loss_limit):
            blockers.append("MAX_TRADE_LOSS_LIMIT_EXCEEDED")
        status = "passed" if not blockers else "blocked"
        report = self.reports.save_report({
            "run_id": run_id, "snapshot_id": snapshot_id, "suite_hash": snapshot["suite_hash"],
            "status": status, "out_of_sample": window_type == "out_of_sample",
            "sample_count": len(ordered), "window_type": window_type,
            "out_of_sample_start": out_of_sample_start.isoformat() if out_of_sample_start else None,
            "metrics": {
                "starting_cash": starting_cash, "final_cash": final_account["cash"],
                "final_market_value": final_market_value, "final_equity": final_equity,
                "total_return_pct": total_return, "max_drawdown_pct": max_drawdown,
                "max_trade_loss_pct": max_trade_loss, "fees": fees,
                "fill_count": len(fills), "ledger_balanced": reconciliation["balanced"],
            },
            "blockers": blockers,
            "execution_model": {"participation_rate": participation_rate,
                "slippage_bps": slippage_bps, "fee_rate": fee_rate,
                "fill_rule": "next_executable_bar_only"},
        })
        return BacktestRunResult(report, final_account, tuple(decisions))

    @staticmethod
    def _max_realized_trade_loss(fills: Sequence[Mapping]) -> float:
        positions: dict[str, dict[str, float]] = {}
        max_loss = 0.0
        for fill in fills:
            symbol = fill["symbol"]
            state = positions.setdefault(symbol, {"quantity": 0, "cost": 0.0})
            quantity, gross, fee = int(fill["quantity"]), float(fill["price"]) * int(fill["quantity"]), float(fill["fee"])
            if fill["side"] == "BUY":
                state["quantity"] += quantity
                state["cost"] += gross + fee
            else:
                average = state["cost"] / state["quantity"] if state["quantity"] else 0.0
                cost = average * quantity
                pnl = gross - fee - cost
                if cost > 0:
                    max_loss = max(max_loss, max(0.0, -pnl / cost * 100.0))
                state["quantity"] = max(0, state["quantity"] - quantity)
                state["cost"] = max(0.0, state["cost"] - cost)
        return max_loss
