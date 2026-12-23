"""Shared signal-to-paper-fill orchestration for backtests and live paper runs."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import math
from zoneinfo import ZoneInfo
from typing import Mapping, Sequence

from backend.domains.trading.account_risk import v2_exposure
from backend.strategy_v2.application.decision_runtime import (
    DecisionContext, DecisionResult, SignalType, StrategyRuntime,
)
from backend.strategy_v2.application.errors import BuyReservationError
from backend.strategy_v2.application.execution_model import (
    ExecutionBar, ExecutionRequest, ExecutionResult, FillStatus, NextBarExecutionModel, OrderSide,
)
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.domain.account_state import build_account_state_snapshot


@dataclass(frozen=True, slots=True)
class EngineResult:
    decision: DecisionResult
    execution: ExecutionResult | None
    order: dict | None
    fills: tuple[dict, ...]
    pending_orders: tuple[dict, ...] = ()


class UnifiedExecutionEngine:
    """The same signal and per-Bar order progression is shared by backtest and paper adapters."""

    def __init__(self, runtime: StrategyRuntime, execution_model: NextBarExecutionModel,
                 accounts: SQLitePaperAccountRepository) -> None:
        self.runtime = runtime
        self.execution_model = execution_model
        self.accounts = accounts

    def prepare_account_context(self, context: DecisionContext, account_id: str) -> DecisionContext:
        account = self.accounts.get_account(account_id)
        metadata = context.features.get("__meta__", {})
        metadata = metadata if isinstance(metadata, dict) else {}
        source = str(metadata.get("source") or "").strip()
        source_revision = str(metadata.get("source_revision") or "").strip()
        price_basis = str(metadata.get("price_basis") or "").strip()
        raw_price = context.features.get("bond_price")
        bar_age = (
            (context.as_of - context.bar_timestamp).total_seconds()
            if context.as_of.tzinfo is not None and context.as_of.utcoffset() is not None
            and context.bar_timestamp.tzinfo is not None and context.bar_timestamp.utcoffset() is not None
            else None
        )
        current_mark = (
            float(raw_price) if isinstance(raw_price, (int, float))
            and not isinstance(raw_price, bool) and math.isfinite(float(raw_price))
            and float(raw_price) > 0 and source and source_revision and price_basis
            and bar_age is not None and 0 <= bar_age <= 120
            else None
        )
        supplied_snapshot = context.account_state_snapshot
        marks: dict[str, dict] = {}
        complete_marks = True
        market_value = 0.0
        current_quantity = 0
        for held in account["positions"]:
            symbol = str(held["symbol"])
            quantity = int(held["quantity"])
            mark = None
            if symbol == context.symbol and current_mark is not None:
                mark = {
                    "price": current_mark, "timestamp": context.bar_timestamp.isoformat(),
                    "source": source, "source_revision": source_revision,
                    "price_basis": price_basis,
                }
            elif (supplied_snapshot is not None
                  and supplied_snapshot.account_id == account_id
                  and supplied_snapshot.as_of == context.as_of):
                prior = next((item for item in supplied_snapshot.positions if item.symbol == symbol), None)
                prior_age = (
                    (context.as_of - prior.mark_timestamp).total_seconds()
                    if prior is not None and prior.mark_timestamp is not None else None
                )
                if (prior is not None and prior.mark_valid and prior.mark_price is not None
                        and prior.mark_timestamp is not None and prior_age is not None
                        and 0 <= prior_age <= 120 and prior.mark_source
                        and prior.mark_source_revision and prior.price_basis):
                    mark = {
                        "price": prior.mark_price,
                        "timestamp": prior.mark_timestamp.isoformat() if prior.mark_timestamp else None,
                        "source": prior.mark_source,
                        "source_revision": prior.mark_source_revision,
                        "price_basis": prior.price_basis,
                    }
            if mark is None:
                complete_marks = False
            else:
                marks[symbol] = mark
                market_value += quantity * float(mark["price"])
            if symbol == context.symbol:
                current_quantity = quantity
        if not account["positions"]:
            market_value = 0.0
        if not complete_marks:
            market_value = None
        curve = None
        try:
            curve = self.accounts.record_equity_snapshot(
                account_id=account_id, as_of=context.as_of,
                cash=float(account["cash"]), frozen_cash=float(account["frozen_cash"]),
                market_value=market_value, marks=marks,
                source_revision=source_revision or "unavailable",
            )
        except Exception:
            # A curve conflict or storage failure must fail closed for new risk.
            # Existing-position exits remain evaluable without a trusted curve.
            curve = None
        drawdown = curve.get("drawdown_pct") if curve else None
        curve_revision = curve.get("curve_revision") if curve else None
        try:
            account_snapshot = build_account_state_snapshot(
                account, marks, as_of=context.as_of,
                portfolio_drawdown_pct=drawdown,
                equity_curve_revision=curve_revision,
                fifo_lots=self.accounts.list_position_lots(account_id),
            )
        except (TypeError, ValueError):
            account_snapshot = None
        risk_state = dict(context.risk_state)
        try:
            reversal_state = self.accounts.get_reversal_fill_state(account_id, context.symbol)
            risk_state["first_exit_filled"] = reversal_state["first_exit_filled"]
            risk_state["reversal_fill_state_recovered"] = True
        except Exception:
            # A corrupt or unavailable fill history must not invent lifecycle state.
            risk_state["first_exit_filled"] = None
            risk_state["reversal_fill_state_recovered"] = False
        risk_state["portfolio_drawdown_pct"] = drawdown
        risk_state["daily_loss_pct"] = None
        if curve is not None and curve.get("equity") is not None and float(curve["equity"]) > 0:
            symbol_value = (current_quantity * float(marks[context.symbol]["price"])
                            if context.symbol in marks else (None if current_quantity else 0))
            risk_state.update(v2_exposure(account, context.symbol, curve.get("market_value"), symbol_value))
            try:
                local_date = context.as_of.astimezone(ZoneInfo("Asia/Shanghai")).date()
                session_rows = []
                for row in self.accounts.list_equity_snapshots(account_id, limit=10000):
                    stamp = datetime.fromisoformat(str(row["as_of"]).replace("Z", "+00:00"))
                    if stamp.astimezone(ZoneInfo("Asia/Shanghai")).date() == local_date:
                        session_rows.append((stamp, row))
                if session_rows:
                    session_start = min(session_rows, key=lambda item: item[0])[1].get("equity")
                    current_equity = float(curve["equity"])
                    if isinstance(session_start, (int, float)) and float(session_start) > 0:
                        risk_state["daily_loss_pct"] = max(
                            0.0, (float(session_start) - current_equity) / float(session_start) * 100.0,
                        )
            except (TypeError, ValueError, KeyError):
                risk_state["daily_loss_pct"] = None
        else:
            risk_state["single_bond_position_pct"] = None
            risk_state["total_position_pct"] = None
        if current_quantity <= 0:
            risk_state["estimated_loss_pct"] = 0.0
            risk_state.setdefault("stop_triggered", False)
        elif current_mark is not None:
            held = next((item for item in account["positions"] if item["symbol"] == context.symbol), None)
            average_price = float(held["average_price"]) if held is not None else 0.0
            risk_state["estimated_loss_pct"] = (
                max(0.0, (average_price - current_mark) / average_price * 100.0)
                if average_price > 0 else None
            )
            risk_state.setdefault("stop_triggered", False)
        else:
            risk_state["estimated_loss_pct"] = None
            risk_state["stop_triggered"] = None
        return replace(
            context, account_id=account_id, account_state_snapshot=account_snapshot,
            position_quantity=current_quantity,
            available_cash=float(account["cash"]) - float(account["frozen_cash"]),
            risk_state=risk_state,
        )

    @staticmethod
    def _execution_request(order: dict) -> ExecutionRequest:
        return ExecutionRequest(
            signal_timestamp=datetime.fromisoformat(order["signal_timestamp"]),
            side=OrderSide(order["side"]),
            quantity=int(order["remaining_quantity"]),
            limit_price=order["limit_price"],
            participation_rate=float(order["participation_rate"]),
            slippage_bps=float(order["slippage_bps"]),
            fee_rate=float(order["fee_rate"]),
            max_wait_bars=1,
        )

    def _process_order_bar(self, order: dict, bar: ExecutionBar,
                           worker_fence: Mapping[str, Any] | None = None) -> dict:
        if bar.is_closed is not True:
            raise ValueError("pending orders can only advance on a completed Bar")
        signal_time = datetime.fromisoformat(order["signal_timestamp"])
        if bar.timestamp <= signal_time:
            raise ValueError("pending order can only advance on a Bar after its signal")
        if int(order["bars_waited"]) >= int(order["max_wait_bars"]):
            expired = self.accounts.expire_order(
                order["order_id"],
                idempotency_key=f'{order["idempotency_key"]}|expire-after-{order["bars_waited"]}',
                worker_fence=worker_fence,
            )
            return {"order": expired, "execution": None, "fills": ()}
        last_processed = order.get("last_processed_bar_timestamp")
        if last_processed is not None and bar.timestamp <= datetime.fromisoformat(last_processed):
            return {"order": self.accounts.get_order(order["order_id"]), "execution": None, "fills": ()}

        # A crash may happen after the fill transaction commits but before the
        # wait-counter transaction. Complete progression without replaying a fill
        # with a different remaining quantity on the same Bar.
        prior_bar_fills = [
            fill for fill in self.accounts.list_fills(order["order_id"])
            if fill["timestamp"] == bar.timestamp.isoformat()
        ]
        if prior_bar_fills:
            progressed = self.accounts.mark_order_bar_processed(
                order["order_id"], bar.timestamp, worker_fence=worker_fence,
            )
            if progressed["status"] in {"open", "partial"} and progressed["bars_waited"] >= progressed["max_wait_bars"]:
                progressed = self.accounts.expire_order(
                    order["order_id"],
                    idempotency_key=f'{order["idempotency_key"]}|expire-after-{progressed["bars_waited"]}',
                    worker_fence=worker_fence,
                )
            return {"order": progressed, "execution": None, "fills": tuple(prior_bar_fills)}

        execution = self.execution_model.execute(self._execution_request(order), [bar])
        recorded = []
        for fill in execution.fills:
            recorded.append(self.accounts.record_fill(
                order_id=order["order_id"], timestamp=fill.timestamp, quantity=fill.quantity,
                price=fill.price, fee=fill.fee,
                idempotency_key=f'{order["idempotency_key"]}|fill|{fill.timestamp.isoformat()}',
                worker_fence=worker_fence,
            ))
        progressed = self.accounts.mark_order_bar_processed(
            order["order_id"], bar.timestamp, worker_fence=worker_fence,
        )
        if progressed["status"] in {"open", "partial"} and progressed["bars_waited"] >= progressed["max_wait_bars"]:
            progressed = self.accounts.expire_order(
                order["order_id"],
                idempotency_key=f'{order["idempotency_key"]}|expire-after-{progressed["bars_waited"]}',
                worker_fence=worker_fence,
            )
        else:
            progressed = self.accounts.get_order(order["order_id"])
        return {"order": progressed, "execution": execution, "fills": tuple(recorded)}

    def advance_pending_orders(self, *, account_id: str, symbol: str, completed_bar: ExecutionBar,
                               run_id: str | None = None,
                               worker_fence: Mapping[str, Any] | None = None) -> list[dict]:
        """Advance persisted orders by one completed Bar, scoped to its symbol.

        The wait counter and last processed timestamp live in SQLite, so a new
        engine instance can recover open orders after process restart.
        """
        if completed_bar.is_closed is not True:
            raise ValueError("pending orders can only advance on a completed Bar")
        outcomes = []
        for order in self.accounts.list_open_orders(account_id, run_id=run_id, symbol=symbol):
            signal_time = datetime.fromisoformat(order["signal_timestamp"])
            if completed_bar.timestamp <= signal_time:
                continue
            if int(order["bars_waited"]) >= int(order["max_wait_bars"]):
                outcomes.append(self._process_order_bar(order, completed_bar, worker_fence=worker_fence))
                continue
            last = order.get("last_processed_bar_timestamp")
            if last is not None and completed_bar.timestamp <= datetime.fromisoformat(last):
                continue
            outcomes.append(self._process_order_bar(order, completed_bar, worker_fence=worker_fence))
        return outcomes

    def evaluate_batch(
        self, contexts: Sequence[DecisionContext], *, participation_rate: float = 0.05,
    ) -> tuple[tuple[DecisionContext, DecisionResult], ...]:
        """Evaluate one completed timestamp as a deterministic decision batch.

        Every member must already have been prepared from the same pre-trade
        account snapshot. This method deliberately performs no order submission,
        reservation, cancellation, or Fill recording. StrategyRuntime may still
        advance its per-symbol bar-signal state; callers must therefore provide
        unique symbol/bar identities and a stable batch retry policy.
        """
        batch = tuple(contexts)
        if not batch:
            raise ValueError("decision batch cannot be empty")
        first = batch[0]
        if any(item.bar_timestamp != first.bar_timestamp for item in batch):
            raise ValueError("decision batch must contain one bar timestamp")
        if any(item.as_of != first.as_of for item in batch):
            raise ValueError("decision batch must share one as_of timestamp")
        if any(
            item.run_id != first.run_id
            or item.snapshot_id != first.snapshot_id
            or item.timeframe != first.timeframe
            or item.execution_mode != first.execution_mode
            or item.account_id != first.account_id
            or item.available_cash != first.available_cash
            or item.account_state_snapshot != first.account_state_snapshot
            for item in batch
        ):
            raise ValueError("decision batch members must share run, suite, timeframe and pre-trade account snapshot")
        symbols = [item.symbol for item in batch]
        if len(symbols) != len(set(symbols)):
            raise ValueError("decision batch contains duplicate symbol/bar identity")
        ordered = tuple(sorted(batch, key=lambda item: item.symbol))
        return tuple(
            self.evaluate_context(item, participation_rate=participation_rate)
            for item in ordered
        )

    def evaluate_context(
        self, context: DecisionContext, *, participation_rate: float = 0.05,
    ) -> tuple[DecisionContext, DecisionResult]:
        """Evaluate one prepared context without submitting orders or recording fills.

        Portfolio callers may prepare every context in a timestamp batch from the
        same pre-trade account snapshot, evaluate them all, then allocate risk before
        invoking execute_decision for any member.
        """
        context = replace(
            context,
            risk_state={**dict(context.risk_state), "participation_rate": float(participation_rate)},
        )
        return context, self.runtime.evaluate(context)

    def execute_decision(
        self, context: DecisionContext, decision: DecisionResult, *,
        account_id: str, future_bars: Sequence[ExecutionBar],
        order_quantity: int | None = None,
        participation_rate: float = 0.05, slippage_bps: float = 5.0,
        fee_rate: float = 0.0005, max_wait_bars: int = 3,
        worker_fence: Mapping[str, Any] | None = None,
    ) -> EngineResult:
        if decision.signal not in {SignalType.BUY, SignalType.SELL, SignalType.REDUCE}:
            return EngineResult(decision, None, None, ())
        side = OrderSide.BUY if decision.signal is SignalType.BUY else OrderSide.SELL
        pending_orders = self.accounts.list_open_orders(
            account_id, run_id=context.run_id, symbol=context.symbol,
        )
        for pending in pending_orders:
            pending_side = pending.get("side")
            if side is OrderSide.SELL and pending_side == OrderSide.BUY.value:
                self.accounts.cancel_order(
                    pending["order_id"],
                    idempotency_key=(
                        f'{pending["idempotency_key"]}|cancel-before-risk-reduction|'
                        f'{context.bar_timestamp.isoformat()}'
                    ),
                    worker_fence=worker_fence,
                )
                continue
            if pending_side == side.value or (
                side is OrderSide.BUY and pending_side == OrderSide.SELL.value
            ):
                return EngineResult(decision, None, pending, ())
        quantity = order_quantity if side is OrderSide.BUY else context.position_quantity
        native_decision = decision.evidence.get("native_decision")
        native_decision = native_decision if isinstance(native_decision, dict) else {}
        if quantity is None or quantity <= 0:
            return EngineResult(decision, None, None, ())
        if side is OrderSide.BUY and isinstance(native_decision.get("entry"), dict):
            entry_intent = native_decision["entry"]
            requested_add = entry_intent.get("requested_add_exposure_pct")
            risk_result = native_decision.get("risk")
            risk_evidence = (
                risk_result.get("evidence", {})
                if isinstance(risk_result, dict) else {}
            )
            single_exposure_evidence = (
                risk_evidence.get("single_bond_position_pct", {})
                if isinstance(risk_evidence, dict) else {}
            )
            single_limit = (
                single_exposure_evidence.get("limit")
                if isinstance(single_exposure_evidence, dict) else None
            )
            current_exposure = context.risk_state.get("single_bond_position_pct")
            valid_sizing = (
                isinstance(requested_add, (int, float)) and not isinstance(requested_add, bool)
                and math.isfinite(float(requested_add)) and float(requested_add) > 0
                and isinstance(single_limit, (int, float)) and not isinstance(single_limit, bool)
                and math.isfinite(float(single_limit))
                and isinstance(current_exposure, (int, float)) and not isinstance(current_exposure, bool)
                and math.isfinite(float(current_exposure))
            )
            remaining_exposure = (
                float(single_limit) - float(current_exposure) if valid_sizing else 0.0
            )
            if not valid_sizing or remaining_exposure <= 0 or float(requested_add) > remaining_exposure + 1e-9:
                blocked = ExecutionResult(
                    FillStatus.BLOCKED, int(order_quantity or 0), 0, int(order_quantity or 0), (),
                    "REVERSAL_EXPOSURE_SIZING_BLOCKED",
                    "多周期反转增量仓位缺少有效风险上限证据或超过单债剩余风险额度",
                    ("REVERSAL_EXPOSURE_SIZING_BLOCKED",),
                )
                return EngineResult(decision, blocked, None, ())
            # order_quantity is the caller's maximum quantity under the remaining
            # account/risk budget. Scale it to this strategy tranche's share of
            # the remaining single-bond exposure allowance.
            quantity = scale_reversal_entry_quantity(
                int(order_quantity), requested_add_exposure_pct=float(requested_add),
                current_exposure_pct=float(current_exposure),
                single_bond_limit_pct=float(single_limit), lot_size=10,
            )
            if quantity < 10:
                blocked = ExecutionResult(
                    FillStatus.BLOCKED, int(order_quantity or 0), 0, int(order_quantity or 0), (),
                    "REVERSAL_TRANCHE_BELOW_LOT_SIZE",
                    "当前增量仓位低于可转债最小 10 张交易单位",
                    ("REVERSAL_TRANCHE_BELOW_LOT_SIZE",),
                )
                return EngineResult(decision, blocked, None, ())
        elif decision.signal is SignalType.REDUCE and isinstance(native_decision.get("exit"), dict):
            exit_ratio = native_decision["exit"].get("exit_ratio")
            if (not isinstance(exit_ratio, (int, float)) or isinstance(exit_ratio, bool)
                    or not math.isfinite(float(exit_ratio)) or not 0 < float(exit_ratio) <= 1):
                blocked = ExecutionResult(
                    FillStatus.BLOCKED, context.position_quantity, 0, context.position_quantity, (),
                    "REVERSAL_EXIT_RATIO_INVALID", "分批退出比例缺失或无效",
                    ("REVERSAL_EXIT_RATIO_INVALID",),
                )
                return EngineResult(decision, blocked, None, ())
            quantity = reversal_exit_quantity(
                context.position_quantity, exit_ratio=float(exit_ratio), lot_size=10,
            )
        if quantity is None or quantity <= 0:
            return EngineResult(decision, None, None, ())
        if not isinstance(max_wait_bars, int) or isinstance(max_wait_bars, bool) or max_wait_bars < 1:
            raise ValueError("max_wait_bars must be a positive integer")
        mark = context.features.get("bond_price")
        if side is OrderSide.BUY and (
            not isinstance(mark, (int, float)) or isinstance(mark, bool)
            or not math.isfinite(float(mark)) or mark <= 0
        ):
            return EngineResult(decision, None, None, ())
        # Buy reservation uses the signal-time mark. A sell exit does not require
        # a trusted signal-time mark; its executable price comes from the next Bar.
        slip = slippage_bps / 10000.0
        reserve_price = float(mark) * (1.0 + slip) if side is OrderSide.BUY else 0.01
        buy_binding = decision.strategy_bindings.get("buy", {})
        sell_binding = decision.strategy_bindings.get("sell", {})
        risk_binding = decision.strategy_bindings.get("risk", {})
        strategy_binding = (
            risk_binding if decision.reason_code == "MAX_TRADE_LOSS_EXIT"
            else buy_binding if side is OrderSide.BUY else sell_binding
        )
        strategy_version = f'{strategy_binding.get("asset_id", "unknown")}@v{strategy_binding.get("version", 0)}'
        idempotency = "|".join((
            context.run_id, context.symbol, context.timeframe,
            context.bar_timestamp.isoformat(), strategy_version, decision.signal.value,
        ))
        try:
            order = self.accounts.submit_order(
                account_id=account_id, run_id=context.run_id, snapshot_id=context.snapshot_id,
                symbol=context.symbol, side=side.value, quantity=quantity,
                limit_price=reserve_price, fee_rate=fee_rate, idempotency_key=idempotency,
                signal_timestamp=context.bar_timestamp, strategy_version=strategy_version,
                participation_rate=participation_rate, slippage_bps=slippage_bps,
                max_wait_bars=max_wait_bars,
                decision_reason_code=decision.reason_code,
                worker_fence=worker_fence,
            )
        except BuyReservationError as exc:
            blocked = ExecutionResult(FillStatus.BLOCKED, quantity, 0, quantity, (),
                                      exc.code, str(exc), (exc.code,))
            return EngineResult(decision, blocked, None, ())
        fills = []
        execution = None
        # Process only the first subsequent completed Bar. Partial/unfilled
        # quantity remains open and can be advanced by later completed Bars.
        first_bar = next((
            bar for bar in future_bars
            if bar.timestamp > context.bar_timestamp and bar.is_closed
        ), None)
        if first_bar is not None:
            outcome = self._process_order_bar(order, first_bar, worker_fence=worker_fence)
            order = outcome["order"]
            execution = outcome["execution"]
            fills.extend(outcome["fills"])
        else:
            order = self.accounts.get_order(order["order_id"])
        return EngineResult(decision, execution, order, tuple(fills))

    def process_bar(self, context: DecisionContext, *, account_id: str,
                    future_bars: Sequence[ExecutionBar], order_quantity: int | None = None,
                    participation_rate: float = 0.05, slippage_bps: float = 5.0,
                    fee_rate: float = 0.0005, max_wait_bars: int = 3,
                    worker_fence: Mapping[str, Any] | None = None) -> EngineResult:
        if context.execution_mode == "paper":
            context = self.prepare_account_context(context, account_id)
        context, decision = self.evaluate_context(
            context, participation_rate=participation_rate,
        )
        return self.execute_decision(
            context, decision, account_id=account_id, future_bars=future_bars,
            order_quantity=order_quantity, participation_rate=participation_rate,
            slippage_bps=slippage_bps, fee_rate=fee_rate,
            max_wait_bars=max_wait_bars, worker_fence=worker_fence,
        )


class HistoricalBacktestAdapter:
    def __init__(self, engine: UnifiedExecutionEngine) -> None:
        self.engine = engine

    def process_bar(self, context: DecisionContext, *, account_id: str,
                    completed_bar: ExecutionBar, **kwargs) -> EngineResult:
        if context.execution_mode != "backtest":
            raise ValueError("HistoricalBacktestAdapter requires backtest-mode context")
        if not context.closed_bar or completed_bar.timestamp != context.bar_timestamp:
            raise ValueError("adapter requires the matching completed signal Bar")
        pending = self.engine.advance_pending_orders(
            account_id=account_id, symbol=context.symbol,
            completed_bar=completed_bar, run_id=context.run_id,
        )
        # An earlier order can fill on this Bar. The caller's pre-Bar position
        # and frozen cash no longer describe the ledger used for this decision.
        context = self.engine.prepare_account_context(context, account_id)
        result = self.engine.process_bar(
            context, account_id=account_id, future_bars=(), **kwargs,
        )
        return EngineResult(
            result.decision, result.execution, result.order, result.fills, tuple(pending),
        )


class RealtimePaperAdapter:
    def __init__(self, engine: UnifiedExecutionEngine) -> None:
        self.engine = engine

    def process_completed_bar(self, context: DecisionContext, *, account_id: str,
                              completed_bar: ExecutionBar, **kwargs) -> EngineResult:
        if context.execution_mode != "paper":
            raise ValueError("RealtimePaperAdapter only accepts paper-mode context")
        if not context.closed_bar or completed_bar.timestamp != context.bar_timestamp:
            raise ValueError("adapter requires the matching completed signal Bar")
        worker_fence = kwargs.pop("worker_fence", None)
        pending = self.engine.advance_pending_orders(
            account_id=account_id, symbol=context.symbol,
            completed_bar=completed_bar, run_id=context.run_id,
            worker_fence=worker_fence,
        )
        result = self.engine.process_bar(
            context, account_id=account_id, future_bars=(),
            worker_fence=worker_fence, **kwargs,
        )
        return EngineResult(
            result.decision, result.execution, result.order, result.fills, tuple(pending),
        )
