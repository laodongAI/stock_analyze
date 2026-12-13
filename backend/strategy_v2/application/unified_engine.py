"""Shared signal-to-paper-fill orchestration for backtests and live paper runs."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from backend.strategy_v2.application.decision_runtime import (
    DecisionContext, DecisionResult, SignalType, StrategyRuntime,
)
from backend.strategy_v2.application.execution_model import (
    ExecutionBar, ExecutionRequest, ExecutionResult, FillStatus, NextBarExecutionModel, OrderSide,
)
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository


@dataclass(frozen=True, slots=True)
class EngineResult:
    decision: DecisionResult
    execution: ExecutionResult | None
    order: dict | None
    fills: tuple[dict, ...]


class UnifiedExecutionEngine:
    """The same process_bar method is called by historical and real-time adapters."""

    def __init__(self, runtime: StrategyRuntime, execution_model: NextBarExecutionModel,
                 accounts: SQLitePaperAccountRepository) -> None:
        self.runtime = runtime
        self.execution_model = execution_model
        self.accounts = accounts

    def process_bar(self, context: DecisionContext, *, account_id: str,
                    future_bars: Sequence[ExecutionBar], order_quantity: int | None = None,
                    participation_rate: float = 0.05, slippage_bps: float = 5.0,
                    fee_rate: float = 0.0005, max_wait_bars: int = 3) -> EngineResult:
        decision = self.runtime.evaluate(context)
        if decision.signal not in {SignalType.BUY, SignalType.SELL, SignalType.REDUCE}:
            return EngineResult(decision, None, None, ())
        side = OrderSide.BUY if decision.signal is SignalType.BUY else OrderSide.SELL
        quantity = order_quantity if side is OrderSide.BUY else context.position_quantity
        if quantity is None or quantity <= 0:
            return EngineResult(decision, None, None, ())
        request = ExecutionRequest(
            signal_timestamp=context.bar_timestamp, side=side, quantity=quantity,
            participation_rate=participation_rate, slippage_bps=slippage_bps,
            fee_rate=fee_rate, max_wait_bars=max_wait_bars,
        )
        execution = self.execution_model.execute(request, future_bars)
        slip = slippage_bps / 10000.0
        projected = [
            bar.close * (1.0 + slip if side is OrderSide.BUY else 1.0 - slip)
            for bar in future_bars if bar.timestamp > context.bar_timestamp and bar.is_closed
            and not bar.is_suspended and bar.open > 0
        ][:max_wait_bars]
        if projected:
            reserve_price = max(projected) if side is OrderSide.BUY else min(projected)
        else:
            reserve_price = context.features.get("bond_price")
            if not isinstance(reserve_price, (int, float)) or isinstance(reserve_price, bool) or reserve_price <= 0:
                return EngineResult(decision, execution, None, ())
        buy_binding = decision.strategy_bindings.get("buy", {})
        sell_binding = decision.strategy_bindings.get("sell", {})
        risk_binding = decision.strategy_bindings.get("risk", {})
        if decision.reason_code == "MAX_TRADE_LOSS_EXIT":
            strategy_binding = risk_binding
        else:
            strategy_binding = buy_binding if side is OrderSide.BUY else sell_binding
        strategy_version = f"{strategy_binding.get('asset_id', 'unknown')}@v{strategy_binding.get('version', 0)}"
        idempotency = "|".join((
            context.run_id, context.symbol, context.timeframe,
            context.bar_timestamp.isoformat(), strategy_version, decision.signal.value,
        ))
        order = self.accounts.submit_order(
            account_id=account_id, run_id=context.run_id, snapshot_id=context.snapshot_id,
            symbol=context.symbol, side=side.value, quantity=quantity,
            limit_price=reserve_price, fee_rate=fee_rate, idempotency_key=idempotency,
            signal_timestamp=context.bar_timestamp, strategy_version=strategy_version,
        )
        fills = []
        for index, fill in enumerate(execution.fills):
            recorded = self.accounts.record_fill(
                order_id=order["order_id"], timestamp=fill.timestamp, quantity=fill.quantity,
                price=fill.price, fee=fill.fee, idempotency_key=f"{idempotency}|fill|{fill.timestamp.isoformat()}|{index}",
            )
            fills.append(recorded)
        if execution.status is FillStatus.BLOCKED:
            self.accounts.cancel_order(order["order_id"], idempotency_key=f"{idempotency}|cancel")
        elif execution.status in {FillStatus.EXPIRED, FillStatus.PARTIAL}:
            # The execution model has already consumed its bounded wait window.
            # Do not leave the unfilled remainder open/frozen indefinitely.
            self.accounts.expire_order(order["order_id"], idempotency_key=f"{idempotency}|expire")
        return EngineResult(decision, execution, self.accounts.get_order(order["order_id"]), tuple(fills))


class HistoricalBacktestAdapter:
    def __init__(self, engine: UnifiedExecutionEngine) -> None:
        self.engine = engine

    def process_bar(self, context: DecisionContext, **kwargs) -> EngineResult:
        if context.execution_mode != "backtest":
            raise ValueError("HistoricalBacktestAdapter requires backtest-mode context")
        return self.engine.process_bar(context, **kwargs)


class RealtimePaperAdapter:
    def __init__(self, engine: UnifiedExecutionEngine) -> None:
        self.engine = engine

    def process_completed_bar(self, context: DecisionContext, **kwargs) -> EngineResult:
        if context.execution_mode != "paper":
            raise ValueError("RealtimePaperAdapter only accepts paper-mode context")
        return self.engine.process_bar(context, **kwargs)
