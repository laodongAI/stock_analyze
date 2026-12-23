"""Reproducible backtest runner over the shared decision and execution engine."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
import math
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from backend.domains.trading.account_risk import v2_exposure
from backend.domains.trading.order_risk import as_decimal, buy_budget
from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.application.execution_model import ExecutionBar, NextBarExecutionModel
from backend.strategy_v2.application.unified_engine import UnifiedExecutionEngine
from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
from backend.strategy_v2.infrastructure.backtest_run_repository import BacktestRunRepository
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.application.decision_runtime import StrategyRuntime
from backend.strategy_v2.application.trade_reconstructor import rebuild_round_trips
from backend.strategy_v2.domain.account_state import build_account_state_snapshot


def _json_safe(value):
    """Normalize scalar/container values before hashing immutable evidence."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "tolist"):
        return _json_safe(value.tolist())
    if hasattr(value, "item"):
        return _json_safe(value.item())
    raise TypeError(f"unsupported value in backtest evidence: {type(value).__name__}")


def _normalized_market_snapshot(context: DecisionContext) -> dict:
    """Return canonical OHLCV + indicator evidence without conflating V2 decisions."""
    raw = context.features.get("__market_bar__")
    meta = context.features.get("__meta__", {})
    raw = raw if isinstance(raw, Mapping) else {}
    meta = meta if isinstance(meta, Mapping) else {}
    numeric = {}
    for key in ("open", "high", "low", "close", "volume"):
        value = raw.get(key)
        valid = (
            isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value))
        )
        numeric[key] = float(value) if valid else None
    o, h, low, close, volume = (numeric[key] for key in ("open", "high", "low", "close", "volume"))
    ohlc_valid = (
        all(value is not None for value in (o, h, low, close, volume))
        and h >= max(o, close, low) and low <= min(o, close, h) and volume >= 0
    )
    timestamp = raw.get("timestamp")
    source_revision = raw.get("source_revision") or meta.get("source_revision")
    timeframe = raw.get("timeframe") or context.timeframe
    timestamp_valid = timestamp == context.bar_timestamp.isoformat()
    indicator_values = {
        str(key): value for key, value in context.features.items()
        if not str(key).startswith("__") and key not in {"bar_timestamp", "timeframe"}
    }
    return {
        "schema_version": 1,
        "timestamp": timestamp,
        "as_of": raw.get("as_of") or meta.get("as_of"),
        "timeframe": timeframe,
        "ohlcv": numeric,
        "ohlcv_valid": bool(ohlc_valid),
        "closed_bar": raw.get("is_closed") is True and context.closed_bar is True,
        "timestamp_valid": timestamp_valid,
        "source": raw.get("source") or meta.get("source"),
        "source_revision": source_revision,
        "price_basis": raw.get("price_basis") or meta.get("price_basis"),
        "volume": {
            "unit": raw.get("volume_unit", "unknown"),
            "source": raw.get("volume_source"),
            "mode": raw.get("volume_mode"),
            "period": raw.get("volume_period"),
            "trusted": raw.get("volume_trusted") is True,
        },
        "data_quality": {
            "fresh": meta.get("fresh") is True,
            "validity": meta.get("validity"),
            "warmup_complete": meta.get("warmup_complete") is True,
            "feature_validity": dict(meta.get("feature_validity", {}))
                if isinstance(meta.get("feature_validity"), Mapping) else {},
        },
        "indicator_snapshot": indicator_values,
        "indicator_implementation": raw.get("indicator_implementation"),
        "complete": bool(
            ohlc_valid and timestamp_valid and context.as_of == context.bar_timestamp
            and context.closed_bar and raw.get("is_closed") is True
            and isinstance(source_revision, str) and bool(source_revision)
            and bool(raw.get("source") or meta.get("source"))
            and bool(raw.get("price_basis") or meta.get("price_basis"))
            and meta.get("fresh") is True and meta.get("validity") == "valid"
        ),
    }


OrderSizer = Callable[[DecisionContext], int | None]


@dataclass(frozen=True, slots=True)
class BacktestTimestampBatch:
    """All symbol contexts observed at one completed market timestamp."""

    timestamp: datetime
    contexts: tuple[DecisionContext, ...]


def _group_contexts_by_timestamp(
    contexts: Sequence[DecisionContext],
) -> tuple[BacktestTimestampBatch, ...]:
    """Create deterministic timestamp batches without changing per-symbol order."""
    grouped: dict[datetime, list[DecisionContext]] = {}
    seen: set[tuple[str, datetime]] = set()
    for context in contexts:
        identity = (context.symbol, context.bar_timestamp)
        if identity in seen:
            raise ValueError("duplicate symbol/bar timestamp in backtest contexts")
        seen.add(identity)
        grouped.setdefault(context.bar_timestamp, []).append(context)
    return tuple(
        BacktestTimestampBatch(
            timestamp=timestamp,
            contexts=tuple(sorted(items, key=lambda item: item.symbol)),
        )
        for timestamp, items in sorted(grouped.items(), key=lambda item: item[0])
    )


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
        self.runs = BacktestRunRepository(accounts.database_path)
        self.engine = UnifiedExecutionEngine(
            runtime or StrategyRuntime(SQLiteStrategyRepository(accounts.database_path), suites),
            NextBarExecutionModel(), accounts,
        )

    def run(self, *, run_id: str, snapshot_id: str, account_name: str,
            starting_cash: float, contexts: Sequence[DecisionContext],
            future_bars_by_timestamp: Mapping[datetime, Sequence[ExecutionBar]],
            future_bars_by_symbol_timestamp: Mapping[tuple[str, datetime], Sequence[ExecutionBar]] | None = None,
            order_sizer: OrderSizer | None = None, window_type: str = "in_sample",
            out_of_sample_start: datetime | None = None,
            participation_rate: float = 0.05, slippage_bps: float = 5.0,
            fee_rate: float = 0.0005, run_already_created: bool = False,
            data_provenance: Mapping | None = None,
            lease_guard: Callable[[], None] | None = None) -> BacktestRunResult:
        if window_type not in {"in_sample", "out_of_sample"}:
            raise ValueError("window_type must be in_sample or out_of_sample")
        if not contexts:
            raise ValueError("backtest contexts cannot be empty")
        if any(context.execution_mode != "backtest" for context in contexts):
            raise ValueError("BacktestRunner only accepts server-built backtest-mode contexts")
        if any(context.run_id != run_id or context.snapshot_id != snapshot_id for context in contexts):
            raise ValueError("all contexts must bind to the same run_id and suite snapshot")
        timestamp_batches = _group_contexts_by_timestamp(contexts)
        # Flattening these canonical batches preserves the existing single-symbol
        # execution order exactly. The multi-symbol guard remains until the batch
        # decision/allocation/ledger transaction is implemented and accepted.
        ordered = tuple(
            context for batch in timestamp_batches for context in batch.contexts
        )
        if len({item.symbol for item in ordered}) != 1:
            raise ValueError("当前历史 Runner 仅支持单一可转债标的；多标的组合账本尚未验收")
        if len({item.timeframe for item in ordered}) != 1:
            raise ValueError("单次历史 Runner 必须使用同一 Bar 周期，不能混合周期重建交易回合")
        snapshot = self.suites.get_snapshot(snapshot_id)
        suite_version = self.suites.get_version(snapshot["suite_id"], snapshot["suite_version"])
        suite_version_created_at = datetime.fromisoformat(
            str(suite_version["created_at"]).replace("Z", "+00:00")
        )
        if suite_version_created_at.tzinfo is None:
            raise ValueError("套装版本冻结时间缺少时区，不能验证样本外区间")
        risk_metadata = snapshot["dependencies"].get("risk", {}).get("metadata", {})
        risk_policy = risk_metadata.get("risk_policy", {}) if isinstance(risk_metadata, Mapping) else {}
        if not isinstance(risk_policy, Mapping) or not risk_policy:
            native_risk = risk_metadata.get("native_contract", {}) if isinstance(risk_metadata, Mapping) else {}
            limits = native_risk.get("limits", {}) if isinstance(native_risk, Mapping) else {}
            risk_policy = {
                "max_trade_loss_pct": limits.get("max_trade_loss_pct"),
                "stop_loss_pct": limits.get("max_trade_loss_pct"),
                "max_single_bond_position_pct": limits.get("max_single_position_pct"),
                "max_total_position_pct": limits.get("max_total_exposure_pct"),
            } if isinstance(limits, Mapping) else {}
        stop_loss_pct = risk_policy.get("stop_loss_pct") if isinstance(risk_policy, Mapping) else None
        valid_stop_loss = (
            isinstance(stop_loss_pct, (int, float)) and not isinstance(stop_loss_pct, bool)
            and math.isfinite(float(stop_loss_pct)) and 0 < float(stop_loss_pct) <= 2
        )
        if window_type == "out_of_sample":
            if out_of_sample_start is None or out_of_sample_start.tzinfo is None:
                raise ValueError("out-of-sample run requires timezone-aware out_of_sample_start")
            if out_of_sample_start <= suite_version_created_at:
                raise ValueError("样本外区间必须严格晚于不可变套装版本冻结时间；历史已知数据只能作为样本内研究")
            if any(context.bar_timestamp < out_of_sample_start for context in ordered):
                raise ValueError("out-of-sample contexts include bars before the declared OOS window")
        elif out_of_sample_start is not None:
            raise ValueError("in-sample run must not set out_of_sample_start")

        context_revisions = sorted({
            str(context.features.get("__meta__", {}).get("source_revision", ""))
            for context in contexts
        })
        run_request = {
            "account_name": account_name, "starting_cash": starting_cash,
            "window_type": window_type,
            "out_of_sample_start": out_of_sample_start.isoformat() if out_of_sample_start else None,
            "participation_rate": participation_rate, "slippage_bps": slippage_bps,
            "fee_rate": fee_rate, "context_count": len(contexts),
            "first_bar": min(item.bar_timestamp for item in contexts).isoformat(),
            "last_bar": max(item.bar_timestamp for item in contexts).isoformat(),
            "symbols": sorted({item.symbol for item in contexts}),
            "timeframes": sorted({item.timeframe for item in contexts}),
            "feature_revisions": context_revisions,
        }
        if run_already_created:
            existing_run = self.runs.get_run(run_id)
            if (existing_run["status"] != "created"
                    or existing_run["snapshot_id"] != snapshot_id
                    or existing_run["suite_hash"] != snapshot["suite_hash"]):
                raise ValueError("预创建回测运行记录与当前套装快照不匹配或状态不正确")
        else:
            self.runs.create_run(
                run_id=run_id, snapshot_id=snapshot_id,
                suite_hash=snapshot["suite_hash"], request=run_request,
            )
        try:
            try:
                if lease_guard is not None:
                    lease_guard()
                account = self.accounts.create_account(account_name, starting_cash)
            except Exception as exc:
                self.runs.transition(
                    run_id, "failed", error_code=type(exc).__name__,
                    error_message=str(exc)[:1000],
                )
                raise
            self.runs.transition(run_id, "running", account_id=account["account_id"])
            last_prices: dict[str, float] = {}
            last_price_timestamps: dict[str, datetime] = {}
            latest_context_timestamps: dict[str, datetime] = {}
            equity_curve: list[dict] = []
            decisions: list[Mapping] = []
            peak = float(starting_cash)
            max_drawdown = 0.0
            current_session_date = None
            session_start_equity = None
            first_exit_filled_symbols: set[str] = set()
            account_state_snapshot_count = 0
            account_state_snapshot_ready_count = 0
            account_equity_curve_snapshot_count = 0
            account_equity_curve_ready_count = 0
            latest_equity_curve_revision: str | None = None
            for bar_index, context in enumerate(ordered):
                if lease_guard is not None:
                    lease_guard()
                price = context.features.get("bond_price")
                current_bar_mark: float | None = None
                latest_context_timestamps[context.symbol] = context.bar_timestamp
                if isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(float(price)) and price > 0:
                    current_bar_mark = float(price)
                    last_prices[context.symbol] = current_bar_mark
                    last_price_timestamps[context.symbol] = context.bar_timestamp
                account_state = self.accounts.get_account(account["account_id"])
                current_position = next((item for item in account_state["positions"]
                                         if item["symbol"] == context.symbol), None)
                position_quantity = 0 if current_position is None else int(current_position["quantity"])
                missing_position_marks = [
                    item["symbol"] for item in account_state["positions"]
                    if (item["symbol"] not in last_prices
                        or last_price_timestamps.get(item["symbol"]) != context.bar_timestamp)
                ]
                market_value_before = sum(
                    item["quantity"] * last_prices.get(item["symbol"], 0.0)
                    for item in account_state["positions"]
                )
                equity_before = float(account_state["cash"]) + market_value_before
                session_date = context.bar_timestamp.astimezone(ZoneInfo("Asia/Shanghai")).date()
                if session_date != current_session_date:
                    current_session_date = session_date
                    session_start_equity = None
                if session_start_equity is None and not missing_position_marks and current_bar_mark is not None:
                    session_start_equity = equity_before
                # Never trust client/context estimates for account-dependent risk.
                # Derive exposure, drawdown, and stop-loss risk from the evolving paper
                # ledger and the current as-of close. A missing mark stays UNKNOWN.
                risk_state = dict(context.risk_state)
                risk_state["first_exit_filled"] = context.symbol in first_exit_filled_symbols
                risk_state["daily_loss_pct"] = (
                    max(0.0, (float(session_start_equity) - equity_before) / float(session_start_equity) * 100.0)
                    if (session_start_equity is not None and float(session_start_equity) > 0
                        and not missing_position_marks and current_bar_mark is not None) else None
                )
                risk_state["participation_rate"] = float(participation_rate)
                current_mark = current_bar_mark
                if equity_before > 0 and not missing_position_marks and current_mark is not None:
                    current_value = position_quantity * current_mark
                    risk_state.update(v2_exposure(account_state, context.symbol, market_value_before,
                                                  current_value))
                    risk_state["portfolio_drawdown_pct"] = (
                        max(0.0, (peak - equity_before) / peak * 100.0) if peak > 0 else 0.0
                    )
                else:
                    risk_state["single_bond_position_pct"] = None
                    risk_state["total_position_pct"] = None
                    risk_state["portfolio_drawdown_pct"] = None

                if not valid_stop_loss:
                    risk_state["estimated_loss_pct"] = None
                    risk_state["stop_triggered"] = None
                elif current_position is None:
                    # Before entry, this is the planned loss budget from entry to
                    # the frozen strategy stop price, not a fabricated market loss.
                    risk_state["estimated_loss_pct"] = float(stop_loss_pct)
                    risk_state["stop_triggered"] = False
                elif current_mark is None or float(current_position["average_price"]) <= 0:
                    risk_state["estimated_loss_pct"] = None
                    risk_state["stop_triggered"] = None
                else:
                    average_entry = float(current_position["average_price"])
                    mark_loss_pct = max(0.0, (average_entry - current_mark) / average_entry * 100.0)
                    risk_state["estimated_loss_pct"] = max(float(stop_loss_pct), mark_loss_pct)
                    stop_price = average_entry * (1.0 - float(stop_loss_pct) / 100.0)
                    risk_state["stop_triggered"] = current_mark <= stop_price
                mark_metadata = context.features.get("__meta__", {})
                mark_revision = str(mark_metadata.get("source_revision") or "")
                price_basis = str(mark_metadata.get("price_basis") or "")
                trusted_marks = {}
                for held in account_state["positions"]:
                    held_symbol = held["symbol"]
                    if (held_symbol in last_prices
                            and last_price_timestamps.get(held_symbol) == context.bar_timestamp
                            and mark_revision and price_basis):
                        trusted_marks[held_symbol] = {
                            "price": last_prices[held_symbol],
                            "timestamp": context.bar_timestamp.isoformat(),
                            "source": "v1_backtest_completed_bar",
                            "source_revision": mark_revision,
                            "price_basis": price_basis,
                        }
                equity_curve_snapshot = self.accounts.record_equity_snapshot(
                    account_id=account["account_id"], as_of=context.as_of,
                    cash=float(account_state["cash"]),
                    frozen_cash=float(account_state["frozen_cash"]),
                    market_value=(
                        market_value_before if not missing_position_marks and mark_revision and price_basis
                        else None
                    ),
                    marks=trusted_marks,
                    source_revision=mark_revision or str(mark_metadata.get("source") or "unknown"),
                )
                drawdown_value = equity_curve_snapshot["drawdown_pct"]
                risk_state["portfolio_drawdown_pct"] = drawdown_value
                if equity_curve_snapshot["peak_equity"] is not None:
                    peak = max(peak, float(equity_curve_snapshot["peak_equity"]))
                account_snapshot = build_account_state_snapshot(
                    account_state, trusted_marks, as_of=context.as_of,
                    portfolio_drawdown_pct=drawdown_value,
                    equity_curve_revision=equity_curve_snapshot["curve_revision"],
                    fifo_lots=self.accounts.list_position_lots(account["account_id"]),
                )
                account_state_snapshot_count += 1
                if account_snapshot.can_increase_risk:
                    account_state_snapshot_ready_count += 1
                account_equity_curve_snapshot_count += 1
                latest_equity_curve_revision = equity_curve_snapshot["curve_revision"]
                if (equity_curve_snapshot["quality_status"] == "valid"
                        and drawdown_value is not None and latest_equity_curve_revision):
                    account_equity_curve_ready_count += 1
                execution_context = replace(
                    context, position_quantity=position_quantity,
                    available_cash=float(account_state["cash"]) - float(account_state["frozen_cash"]),
                    risk_state=risk_state, account_id=account["account_id"],
                    account_state_snapshot=account_snapshot, bar_index=bar_index,
                )
                # A historical signal may consume only the immediately next eligible
                # completed Bar. Passing several future Bars to the engine would book
                # fills from later timestamps before the runner reaches those timestamps.
                candidates = (
                    future_bars_by_symbol_timestamp.get((context.symbol, context.bar_timestamp), ())
                    if future_bars_by_symbol_timestamp is not None
                    else future_bars_by_timestamp.get(context.bar_timestamp, ())
                )
                future_bars = tuple(sorted(
                    (
                        bar for bar in candidates
                        if context.bar_timestamp < bar.timestamp <= ordered[-1].bar_timestamp
                        and bar.is_closed
                        and (bar.bar_open_timestamp is None
                             or bar.bar_open_timestamp >= context.bar_timestamp)
                    ),
                    key=lambda bar: bar.timestamp,
                ))[:1]
                sizing = self._buy_sizing(
                    account_state=account_state, current_position=current_position,
                    equity=equity_before, market_value=market_value_before,
                    current_mark=None if missing_position_marks else current_mark,
                    risk_policy=risk_policy, fee_rate=fee_rate, slippage_bps=slippage_bps,
                )
                max_quantity = sizing["max_quantity"]
                requested_quantity = order_sizer(execution_context) if order_sizer else max_quantity
                valid_requested = (
                    isinstance(requested_quantity, int) and not isinstance(requested_quantity, bool)
                    and requested_quantity > 0
                )
                quantity = min(requested_quantity, max_quantity) if valid_requested and max_quantity else None
                if quantity is not None:
                    quantity = (quantity // 10) * 10
                valid_quantity = isinstance(quantity, int) and quantity >= 10
                # Decision evaluation is deliberately separated from order/Fill
                # side effects. A timestamp-batch runner can evaluate every member
                # against one pre-trade snapshot before it calls execute_decision.
                evaluated_batch = self.engine.evaluate_batch(
                    (execution_context,), participation_rate=participation_rate,
                )
                execution_context, decision = evaluated_batch[0]
                outcome = self.engine.execute_decision(
                    execution_context, decision, account_id=account["account_id"],
                    future_bars=future_bars,
                    order_quantity=quantity if valid_quantity else None,
                    participation_rate=participation_rate, slippage_bps=slippage_bps,
                    fee_rate=fee_rate, max_wait_bars=1,
                )
                # A fill is timestamped at the next Bar close. Mark the account at
                # that Bar before advancing the equity curve; never book a future fill
                # against the signal Bar's stale close.
                fill_times = [datetime.fromisoformat(fill["timestamp"]) for fill in outcome.fills]
                for fill_time in fill_times:
                    execution_bar = next(
                        (bar for bar in future_bars if bar.timestamp == fill_time),
                        None,
                    )
                    if execution_bar is not None:
                        last_prices[context.symbol] = float(execution_bar.close)
                        last_price_timestamps[context.symbol] = execution_bar.timestamp
                execution = outcome.execution
                if outcome.fills:
                    post_fill_account = self.accounts.get_account(account["account_id"])
                    remaining_position = next(
                        (item for item in post_fill_account["positions"]
                         if item["symbol"] == context.symbol),
                        None,
                    )
                    if remaining_position is None or int(remaining_position["quantity"]) <= 0:
                        first_exit_filled_symbols.discard(context.symbol)
                    elif (
                        getattr(outcome.decision.signal, "value", outcome.decision.signal) == "REDUCE"
                        and outcome.decision.reason_code == "5M_TOP_REVERSAL_TRIM"
                    ):
                        first_exit_filled_symbols.add(context.symbol)
                execution_detail = {
                    "status": execution.status.value,
                    "reason_code": execution.reason_code,
                    "rejection_codes": list(execution.rejection_codes),
                } if execution else None
                decision_payload = {
                    "execution": execution_detail,
                    "evidence_schema_version": 1,
                    "run_id": run_id,
                    "snapshot_id": snapshot_id,
                    "symbol": context.symbol,
                    "timeframe": context.timeframe,
                    "bar_timestamp": context.bar_timestamp.isoformat(),
                    "as_of": context.as_of.isoformat(),
                    "closed_bar": context.closed_bar,
                    "execution_mode": context.execution_mode,
                    "feature_snapshot": dict(context.features),
                    "market_bar": _normalized_market_snapshot(context),
                    "v2_native_decision": {
                        "signal": outcome.decision.signal.value,
                        "reason_code": outcome.decision.reason_code,
                        "reason": outcome.decision.reason,
                        "truth": dict(outcome.decision.evidence.get("truth", {})),
                        "reasons": dict(outcome.decision.evidence.get("reasons", {})),
                        "semantics": "v2_expression_truth",
                        "schema_version": 1,
                        "position_quantity_before_decision": position_quantity,
                    },
                    "strategy_bindings": {
                        kind: dict(binding)
                        for kind, binding in outcome.decision.strategy_bindings.items()
                    },
                    "decision": {
                        "signal": outcome.decision.signal.value,
                        "reason_code": outcome.decision.reason_code,
                        "reason": outcome.decision.reason,
                        "evidence": dict(outcome.decision.evidence),
                    },
                    "risk_state": dict(risk_state),
                    "buy_sizing": sizing,
                    "order": dict(outcome.order) if outcome.order else None,
                    "fills": [dict(fill) for fill in outcome.fills],
                    "pending_orders": [dict(order) for order in outcome.pending_orders],
                }
                persisted_evidence = self.runs.append_decision_evidence(
                    run_id=run_id, snapshot_id=snapshot_id, symbol=context.symbol,
                    timeframe=context.timeframe, bar_timestamp=context.bar_timestamp.isoformat(),
                    payload=_json_safe(decision_payload),
                )
                decisions.append({
                    "symbol": context.symbol, "bar_timestamp": context.bar_timestamp.isoformat(),
                    "signal": outcome.decision.signal.value, "reason_code": outcome.decision.reason_code,
                    "order_id": outcome.order.get("order_id") if outcome.order else None,
                    "fill_count": len(outcome.fills),
                    "execution": execution_detail,
                    "buy_sizing": sizing,
                    "decision_evidence_id": persisted_evidence["evidence_id"],
                    "decision_evidence_hash": persisted_evidence["payload_hash"],
                    "risk_state": {
                        key: risk_state.get(key) for key in (
                            "estimated_loss_pct", "stop_triggered",
                            "single_bond_position_pct", "total_position_pct",
                            "portfolio_drawdown_pct",
                        )
                    },
                    "evidence": dict(outcome.decision.evidence),
                })
                state = self.accounts.get_account(account["account_id"])
                market_value = sum(
                    position["quantity"] * last_prices.get(position["symbol"], 0.0)
                    for position in state["positions"]
                )
                current_equity = float(state["cash"]) + market_value
                peak = max(peak, current_equity)
                current_drawdown = (peak - current_equity) / peak * 100.0 if peak > 0 else 0.0
                max_drawdown = max(max_drawdown, current_drawdown)
                equity_timestamp = max(
                    [context.bar_timestamp] + fill_times
                )
                equity_point = {
                    "timestamp": equity_timestamp.isoformat(),
                    "equity": current_equity,
                    "drawdown_pct": current_drawdown,
                }
                if equity_curve and equity_curve[-1]["timestamp"] == equity_point["timestamp"]:
                    equity_curve[-1] = equity_point
                else:
                    equity_curve.append(equity_point)
    
            final_account = self.accounts.get_account(account["account_id"])
            reconciliation = self.accounts.reconcile_account(account["account_id"])
            fifo_reconciliation = self.accounts.reconcile_fifo_lots(account["account_id"])
            fills = self.accounts.list_account_fills(account["account_id"], run_id=run_id)
            fifo_lots = self.accounts.list_position_lots(account["account_id"])
            fifo_allocations = self.accounts.list_fill_lot_allocations(account["account_id"], run_id=run_id)
            fill_by_id = {str(fill["fill_id"]): fill for fill in fills}
            lot_by_id = {str(lot["lot_id"]): lot for lot in fifo_lots}
            fifo_closed_lots = []
            for allocation in fifo_allocations:
                lot = lot_by_id.get(str(allocation["lot_id"]))
                entry_fill = fill_by_id.get(str(allocation["source_fill_id"]))
                exit_fill = fill_by_id.get(str(allocation["fill_id"]))
                if lot is None or entry_fill is None or exit_fill is None:
                    raise ValueError("FIFO allocation is missing its immutable entry/exit fill lineage")
                qty = int(allocation["quantity"])
                entry_fee = float(allocation["allocated_entry_cost"]) - float(entry_fill["price"]) * qty
                fifo_closed_lots.append({
                    "code": str(allocation["symbol"]), "entry_fill_id": str(allocation["source_fill_id"]),
                    "exit_fill_id": str(allocation["fill_id"]), "quantity": qty,
                    "pnl": float(allocation["realized_pnl"]), "entry_fee": entry_fee,
                    "exit_fee": float(allocation["allocated_exit_fee"]),
                    "run_id": run_id, "snapshot_id": snapshot_id, "timeframe": ordered[0].timeframe,
                })
            fifo_open_lots = [{
                "symbol": str(lot["symbol"]), "entry_fill_id": str(lot["source_fill_id"]),
                "remaining_quantity": int(lot["remaining_quantity"]),
                "remaining_cost": float(lot["unit_cost"]) * int(lot["remaining_quantity"]),
                "run_id": run_id, "snapshot_id": snapshot_id, "timeframe": ordered[0].timeframe,
            } for lot in fifo_lots if int(lot["remaining_quantity"]) > 0]
            fifo_reconstruction = {
                "method": "FIFO", "run_id": run_id, "snapshot_id": snapshot_id,
                "timeframe": ordered[0].timeframe, "closed_trade_lots": fifo_closed_lots,
                "open_lots": fifo_open_lots,
                "summary": {
                    "buy_quantity": sum(int(x["quantity"]) for x in fills if x["side"] == "BUY"),
                    "sell_quantity": sum(int(x["quantity"]) for x in fills if x["side"] == "SELL"),
                    "closed_quantity": sum(x["quantity"] for x in fifo_closed_lots),
                    "open_quantity": sum(x["remaining_quantity"] for x in fifo_open_lots),
                    "closed_trade_lots": len(fifo_closed_lots), "open_lots": len(fifo_open_lots),
                },
                "storage_reconciliation": fifo_reconciliation,
                "storage_lot_count": len(fifo_lots), "storage_allocation_count": len(fifo_allocations),
            }
            market_bar_evidence = []
            for item in ordered:
                normalized = _normalized_market_snapshot(item)
                if normalized["complete"] is True:
                    market_bar_evidence.append({
                        "run_id": run_id, "snapshot_id": snapshot_id,
                        "symbol": item.symbol, **normalized,
                    })
            market_bars_complete = len(market_bar_evidence) == len(ordered)
            trade_reconstruction = rebuild_round_trips(
                fills, run_id=run_id, snapshot_id=snapshot_id,
                timeframe=ordered[0].timeframe,
                market_bars=market_bar_evidence if market_bars_complete else (),
                market_bars_complete=market_bars_complete,
                as_of_timestamp=ordered[-1].bar_timestamp,
            )
            orders = self.accounts.list_account_orders(account["account_id"], run_id=run_id)
            execution_events = self.accounts.list_account_events(account["account_id"], run_id=run_id)
            decision_evidence_manifest = [
                {
                    "evidence_id": item["evidence_id"],
                    "symbol": item["symbol"],
                    "timeframe": item["timeframe"],
                    "bar_timestamp": item["bar_timestamp"],
                    "payload_hash": item["payload_hash"],
                }
                for item in self.runs.list_decision_evidence(run_id)
            ]
            fees = sum(float(fill["fee"]) for fill in fills)
            max_trade_loss = self._max_realized_trade_loss(fills, last_prices)
            missing_marks = [
                position["symbol"] for position in final_account["positions"]
                if (position["symbol"] not in last_prices
                    or last_price_timestamps.get(position["symbol"])
                    != latest_context_timestamps.get(position["symbol"]))
            ]
            final_market_value = sum(
                position["quantity"] * last_prices.get(position["symbol"], 0.0)
                for position in final_account["positions"]
            )
            final_equity = float(final_account["cash"]) + final_market_value
            total_return = (final_equity / starting_cash - 1.0) * 100.0
            blockers = []
            if not reconciliation["balanced"]:
                blockers.append("LEDGER_NOT_BALANCED")
            if (account_state_snapshot_count != len(ordered)
                    or account_state_snapshot_ready_count != len(ordered)):
                blockers.append("ACCOUNT_STATE_SNAPSHOT_NOT_READY")
            if (account_equity_curve_snapshot_count != len(ordered)
                    or account_equity_curve_ready_count != len(ordered)
                    or not latest_equity_curve_revision):
                blockers.append("ACCOUNT_EQUITY_CURVE_NOT_READY")
            if not fifo_reconciliation["balanced"]:
                blockers.append("FIFO_LOT_RECONCILIATION_FAILED")
            if missing_marks:
                blockers.append("FINAL_MARK_PRICE_MISSING")
            if window_type != "out_of_sample":
                blockers.append("OUT_OF_SAMPLE_REQUIRED")
            if len(ordered) < 100:
                blockers.append("SAMPLE_SIZE_TOO_SMALL")
            if not fills:
                blockers.append("NO_EXECUTED_TRADES")
            if any(
                datetime.fromisoformat(str(fill["timestamp"]).replace("Z", "+00:00"))
                > ordered[-1].bar_timestamp for fill in fills
            ):
                blockers.append("FILL_OUTSIDE_BACKTEST_WINDOW")
            max_dd_limit = risk_policy.get("max_portfolio_drawdown_pct")
            if not isinstance(max_dd_limit, (int, float)) or max_drawdown > float(max_dd_limit):
                blockers.append("MAX_DRAWDOWN_LIMIT_EXCEEDED")
            trade_loss_limit = risk_policy.get("max_trade_loss_pct")
            if not isinstance(trade_loss_limit, (int, float)) or max_trade_loss > float(trade_loss_limit):
                blockers.append("MAX_TRADE_LOSS_LIMIT_EXCEEDED")
            status = "passed" if not blockers else "blocked"
            if lease_guard is not None:
                lease_guard()
            report = self.reports.save_report({
                "run_id": run_id, "snapshot_id": snapshot_id, "suite_hash": snapshot["suite_hash"],
                "status": status, "out_of_sample": window_type == "out_of_sample",
                "account_state_evidence_schema_version": 1,
                "sample_count": len(ordered), "window_type": window_type,
                "suite_version_created_at": suite_version_created_at.isoformat(),
                "window_start": ordered[0].bar_timestamp.isoformat(),
                "window_end": ordered[-1].bar_timestamp.isoformat(),
                "out_of_sample_start": out_of_sample_start.isoformat() if out_of_sample_start else None,
                "decisions": decisions,
                "fills": fills,
                "trade_reconstruction": trade_reconstruction,
                "orders": orders,
                "execution_events": execution_events,
                "decision_evidence_manifest": decision_evidence_manifest,
                "market_bar_manifest": {
                    "bar_count": len(market_bar_evidence),
                    "expected_bar_count": len(ordered),
                    "complete": market_bars_complete,
                    "schema_version": 1,
                },
                "equity_curve": equity_curve,
                "ledger_reconciliation": reconciliation,
                "fifo_lot_reconciliation": fifo_reconciliation,
                "fifo_reconstruction": fifo_reconstruction,
                "metrics": {
                    "starting_cash": starting_cash, "final_cash": final_account["cash"],
                    "final_market_value": final_market_value, "final_equity": final_equity,
                    "total_return_pct": total_return, "max_drawdown_pct": max_drawdown,
                    "max_trade_loss_pct": max_trade_loss, "fees": fees,
                    "fill_count": len(fills), "ledger_balanced": reconciliation["balanced"],
                    "account_state_snapshot_count": account_state_snapshot_count,
                    "account_state_snapshot_ready_count": account_state_snapshot_ready_count,
                    "account_state_snapshot_degraded_count": (
                        account_state_snapshot_count - account_state_snapshot_ready_count
                    ),
                    "account_equity_curve_snapshot_count": account_equity_curve_snapshot_count,
                    "account_equity_curve_ready_count": account_equity_curve_ready_count,
                    "account_equity_curve_ready": (
                        account_equity_curve_snapshot_count == len(ordered)
                        and account_equity_curve_ready_count == len(ordered)
                        and bool(latest_equity_curve_revision)
                    ),
                    "account_equity_curve_revision": latest_equity_curve_revision,
                    "fifo_lots_balanced": fifo_reconciliation["balanced"],
                    "fifo_reconciliation": fifo_reconciliation,
                },
                "blockers": blockers,
                "data_provenance": dict(data_provenance or {}),
                "execution_model": {"participation_rate": participation_rate,
                    "slippage_bps": slippage_bps, "fee_rate": fee_rate,
                    "fill_rule": "next_executable_bar_only"},
            })
            if lease_guard is not None:
                lease_guard()
            terminal_status = "completed" if report["status"] == "passed" else "blocked"
            self.runs.transition(
                run_id, terminal_status, account_id=account["account_id"],
                report_id=report["report_id"],
                result={
                    "report_hash": report["report_hash"],
                    "sample_count": len(ordered),
                    "total_return_pct": total_return,
                    "max_drawdown_pct": max_drawdown,
                    "fill_count": len(fills),
                    "ledger_balanced": reconciliation["balanced"],
                    "fifo_lots_balanced": fifo_reconciliation["balanced"],
                    "account_state_snapshot_count": account_state_snapshot_count,
                    "account_state_snapshot_ready_count": account_state_snapshot_ready_count,
                    "account_equity_curve_ready": (
                        account_equity_curve_snapshot_count == len(ordered)
                        and account_equity_curve_ready_count == len(ordered)
                        and bool(latest_equity_curve_revision)
                    ),
                    "blockers": blockers,
                },
            )
            return BacktestRunResult(report, final_account, tuple(decisions))
        except Exception as exc:
            current = self.runs.get_run(run_id)
            if current["status"] in {"created", "running"}:
                self.runs.transition(
                    run_id, "failed", error_code=type(exc).__name__,
                    error_message=str(exc)[:1000],
                )
            raise

    @staticmethod
    def _buy_sizing(
        *, account_state: Mapping, current_position: Mapping | None,
        equity: float, market_value: float, current_mark: float | None,
        risk_policy: Mapping, fee_rate: float, slippage_bps: float,
    ) -> dict:
        """The signal-time buy ceiling is independent of subsequent execution bars."""
        unavailable = {"status": "DATA_UNAVAILABLE", "max_quantity": 0}
        if not isinstance(risk_policy, Mapping) or not isinstance(account_state, Mapping):
            return unavailable
        values = (
            risk_policy.get("max_trade_loss_pct"), risk_policy.get("stop_loss_pct"),
            risk_policy.get("max_single_bond_position_pct"), risk_policy.get("max_total_position_pct"),
            current_mark, equity, market_value, account_state.get("cash"),
            account_state.get("frozen_cash"), fee_rate, slippage_bps,
        )
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in values):
            return unavailable
        try:
            (max_trade, stop_loss, single_cap, total_cap, price, equity, market_value,
             cash, frozen, fee, bps) = (as_decimal(v, "买入预算参数") for v in values)
        except (TypeError, ValueError):
            return unavailable
        hundred = as_decimal(100, "百分比基数")
        lot = 10
        lot_decimal = as_decimal(lot, "可转债整手数量")
        zero = as_decimal(0, "零")
        one = as_decimal(1, "一")
        if not (zero < stop_loss <= max_trade <= 2 and zero < single_cap <= hundred
                and zero < total_cap <= hundred and price > zero and equity > zero
                and min(market_value, cash, frozen) >= zero and zero <= fee < one and zero <= bps < 10000):
            return unavailable
        current_quantity = 0
        average_entry = zero
        if current_position is not None:
            if not isinstance(current_position, Mapping):
                return unavailable
            raw_quantity = current_position.get("quantity")
            raw_average = current_position.get("average_price")
            if (not isinstance(raw_quantity, int) or isinstance(raw_quantity, bool)
                    or raw_quantity <= 0 or not isinstance(raw_average, (int, float))
                    or isinstance(raw_average, bool) or not math.isfinite(float(raw_average))
                    or float(raw_average) <= 0):
                return unavailable
            current_quantity = raw_quantity
            average_entry = as_decimal(raw_average, "持仓均价")
        slip = bps / as_decimal(10000, "基点换算")
        stop = price * (one - stop_loss / hundred)
        budget = buy_budget(equity=equity, price=price, stop=stop, commission_rate=fee,
                            slippage_rate=slip, risk_fraction=max_trade / hundred)
        reserve = price * (one + slip)
        existing_stop_risk = max(zero, average_entry - stop) * current_quantity
        remaining_risk_budget = max(zero, budget.budget - existing_stop_risk)
        risk_per_new_bond = max(zero, price - stop)
        stop_risk_ceiling = (
            int((remaining_risk_budget / risk_per_new_bond) // lot_decimal) * lot
            if risk_per_new_bond > zero else 0
        )
        current_position_value = current_quantity * price
        remaining_single_bond_value = max(zero, equity * single_cap / hundred - current_position_value)
        ceilings = {
            "stop_risk": min(budget.max_quantity, stop_risk_ceiling),
            "single_bond": int(remaining_single_bond_value // (reserve * lot_decimal)) * lot,
            "portfolio": int(max(zero, equity * total_cap / hundred - market_value - frozen) // (reserve * lot_decimal)) * lot,
            "cash": int(max(zero, cash - frozen) // (reserve * (one + fee) * lot_decimal)) * lot,
        }
        quantity = min(ceilings.values())
        return {
            "status": "SIZED" if quantity else "BELOW_LOT_SIZE",
            "max_quantity": quantity, "quantity_caps": ceilings,
            "risk_budget": str(budget.budget), "risk_per_bond": str(budget.risk_per_bond),
            "pending_cash": str(frozen),
            "signal_price": str(price), "stop_price": str(stop), "reserve_price": str(reserve),
        }

    @staticmethod
    def _max_realized_trade_loss(
        fills: Sequence[Mapping], final_marks: Mapping[str, float] | None = None,
    ) -> float:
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
        for symbol, state in positions.items():
            if state["quantity"] <= 0 or state["cost"] <= 0:
                continue
            mark = (final_marks or {}).get(symbol)
            if isinstance(mark, (int, float)) and not isinstance(mark, bool) and math.isfinite(float(mark)) and mark > 0:
                average_cost = state["cost"] / state["quantity"]
                unrealized_loss = max(0.0, (average_cost - float(mark)) / average_cost * 100.0)
                max_loss = max(max_loss, unrealized_loss)
        return max_loss
