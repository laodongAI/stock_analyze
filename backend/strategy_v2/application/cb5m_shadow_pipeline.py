"""Trusted CB5M Shadow Mode orchestration; explicitly no live execution path."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from typing import Any, Mapping, Sequence

from backend.strategy_v2.application.cb5m_feature_evaluator import evaluate_cb5m_features
from backend.strategy_v2.application.cb5m_shadow_execution import (
    SyntheticExecution, evaluate_trigger_window, simulate_synthetic_execution,
)
from backend.strategy_v2.application.cb5m_shadow_service import CB5MShadowService
from backend.strategy_v2.domain.cb5m_state_machine import CB5MState
from backend.strategy_v2.infrastructure.cb5m_shadow_ledger import CB5MShadowLedger


class CB5MShadowPipeline:
    """Runs server-provided, normalized bars through feature, state and audit layers.

    The collaborators are injected by the server composition root. Request bodies
    must not be forwarded as risk assessments or as verified bar contracts.
    """

    def __init__(self, state_service: CB5MShadowService, ledger: CB5MShadowLedger,
                 replay_tasks: Any | None = None) -> None:
        self._state_service = state_service
        self._ledger = ledger
        self._replay_tasks = replay_tasks

    @staticmethod
    def _id(*parts: object) -> str:
        raw = "|".join(str(part) for part in parts)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def record_rollback(
        self, *, signal_id: str, pool_tier: str, strategy_version: str,
        source_batch_id: str | None, exchange_ts: datetime | None,
        trigger_metrics: Mapping[str, Any], operator_id: str,
        previous_strategy_version: str,
    ) -> bool:
        """Append a rollback decision; the caller owns the release switch."""
        if not operator_id.strip() or not previous_strategy_version.strip():
            raise ValueError("rollback_operator_and_previous_version_required")
        return self._ledger.append_event(
            event_id=f"rollback:{signal_id}:{strategy_version}",
            event_type="STRATEGY_ROLLBACK", signal_id=signal_id,
            pool_tier=pool_tier, strategy_version=strategy_version,
            source_batch_id=source_batch_id, exchange_ts=exchange_ts,
            payload={
                "trigger_metrics": dict(trigger_metrics),
                "operator_id": operator_id,
                "previous_strategy_version": previous_strategy_version,
                "signal_publication_disabled": True,
                "read_only_collection_retained": True,
                "execution_authorized_snapshot": False,
            },
        )

    def append_window_evaluation(
        self, *, identity: CB5MState, signal_id: str, pool_tier: str,
        entry_price: float, breakout_bar_low: float,
        bars_after_trigger: Sequence[Mapping[str, Any]],
        source_batch_id: str | None, trigger_exchange_ts: datetime | None,
        window_bars: int | None = None,
    ) -> dict[str, Any]:
        """Append fixed-window evaluation and, when evidence permits, a paired synthetic exit."""
        config, content_hash = self._state_service.get_strategy_config(identity)
        configured = (
            config.false_breakout_window_bars,
            config.false_breakout_min_mfe_pct,
            config.false_breakout_volume_contraction_ratio,
            config.false_breakout_price_stall_max_pct,
            config.false_breakout_underlying_weak_max_pct,
        )
        if any(value is None for value in configured):
            raise ValueError("versioned_false_breakout_parameters_missing_reimport_strategy_asset")
        if pool_tier not in {"LINKAGE_CORE", "SPECULATIVE_GAMBLE"}:
            raise ValueError("invalid_pool_tier")
        signal_events = self._ledger.list_events(signal_id=signal_id, limit=50)
        if not any(
            row["event_type"] == "SIGNAL" and row["pool_tier"] == pool_tier
            for row in signal_events
        ):
            raise ValueError("shadow_signal_event_not_found_for_evaluation")
        required_bars = int(window_bars or config.false_breakout_window_bars)
        if required_bars not in {3, 6}:
            raise ValueError("window_bars_must_be_3_or_6")
        result = evaluate_trigger_window(
            signal_id=signal_id, entry_price=entry_price,
            breakout_bar_low=breakout_bar_low,
            bars_after_trigger=bars_after_trigger,
            required_bars=required_bars,
            minimum_mfe_pct=float(config.false_breakout_min_mfe_pct),
            volume_contraction_ratio=float(config.false_breakout_volume_contraction_ratio),
            price_stall_max_pct=float(config.false_breakout_price_stall_max_pct),
            underlying_weak_max_pct=float(config.false_breakout_underlying_weak_max_pct),
        )

        entry_event = next((
            row for row in signal_events
            if row["event_type"] == "SYNTHETIC_EXECUTION"
            and (row.get("payload") or {}).get("side") == "BUY"
        ), None)
        round_trip_executable = False
        round_trip_reason = "WINDOW_NOT_COMPLETED" if not result.completed else "ENTRY_SYNTHETIC_EXECUTION_MISSING"
        net_return_after_costs_pct = None
        round_trip_fee_bps = None
        exit_execution = None
        exit_event_written = False

        if result.completed and entry_event is not None:
            entry = entry_event.get("payload") or {}
            if not entry.get("executable"):
                round_trip_reason = "ENTRY_NOT_EXECUTABLE:" + str(entry.get("reason_code") or "UNKNOWN")
            elif entry.get("minimum_notional") is None:
                round_trip_reason = "ENTRY_COST_CONFIG_INCOMPLETE"
            else:
                final_bar = list(bars_after_trigger[:required_bars])[-1]
                exit_execution = simulate_synthetic_execution(
                    side="SELL",
                    best_bid=final_bar.get("best_bid"),
                    best_ask=final_bar.get("best_ask"),
                    reference_price=float(final_bar.get("close")),
                    extra_slippage_bps=float(entry["slippage_bps"]),
                    fee_bps_per_side=float(entry["fee_bps"]),
                    available_notional=final_bar.get("available_notional"),
                    minimum_notional=float(entry["minimum_notional"]),
                )
                exit_ts = None
                raw_exit_ts = final_bar.get("exchange_ts")
                if isinstance(raw_exit_ts, str):
                    try:
                        parsed_exit_ts = datetime.fromisoformat(raw_exit_ts.replace("Z", "+00:00"))
                        if parsed_exit_ts.tzinfo is not None and parsed_exit_ts.utcoffset() is not None:
                            exit_ts = parsed_exit_ts
                    except ValueError:
                        exit_ts = None
                exit_event_id = f"synthetic-exit:{signal_id}:{required_bars}bars"
                exit_event_written = self._ledger.append_event(
                    event_id=exit_event_id,
                    event_type="SYNTHETIC_EXECUTION", signal_id=signal_id,
                    pool_tier=pool_tier,
                    strategy_version=f"{identity.strategy_version}:{content_hash}",
                    source_batch_id=final_bar.get("source_batch_id") or source_batch_id,
                    exchange_ts=exit_ts,
                    payload={
                        **asdict(exit_execution),
                        "execution_leg": "EXIT",
                        "minimum_notional": float(entry["minimum_notional"]),
                        "paired_entry_event_id": entry_event["event_id"],
                        "quote_snapshot": {
                            "best_bid": final_bar.get("best_bid"),
                            "best_ask": final_bar.get("best_ask"),
                            "available_notional": final_bar.get("available_notional"),
                            "reference_close": final_bar.get("close"),
                        },
                        "execution_authorized_snapshot": False,
                        "real_order_sent": False,
                    },
                )
                # append_event returns False for an idempotent retry; the persisted
                # immutable exit is still valid evidence and must remain linkable.
                exit_event_persisted = exit_event_written or any(
                    row.get("event_id") == exit_event_id
                    for row in self._ledger.list_events(signal_id=signal_id, limit=50)
                )
                if not exit_execution.executable:
                    round_trip_reason = "EXIT_NOT_EXECUTABLE:" + exit_execution.reason_code
                elif not exit_event_persisted:
                    round_trip_reason = "EXIT_EVENT_NOT_PERSISTED"
                else:
                    entry_price_filled = float(entry["synthetic_price"])
                    exit_price_filled = float(exit_execution.synthetic_price)
                    round_trip_fee_bps = float(entry.get("fee_bps", 0.0)) + float(exit_execution.fee_bps)
                    net_return_after_costs_pct = (
                        (exit_price_filled / entry_price_filled - 1.0) * 100.0
                        - round_trip_fee_bps / 100.0
                    )
                    round_trip_executable = True
                    round_trip_reason = "PAIRED_SYNTHETIC_ENTRY_EXIT"

        progress_key = "complete" if result.completed else "pending:" + self._id(*[
            row.get("exchange_ts") or row.get("bar_timestamp") or index
            for index, row in enumerate(bars_after_trigger[:required_bars])
        ])[:16]
        event_id = f"evaluation:{signal_id}:{required_bars}bars:{progress_key}"
        written = self._ledger.append_event(
            event_id=event_id, event_type="EVALUATION",
            signal_id=signal_id, pool_tier=pool_tier,
            strategy_version=f"{identity.strategy_version}:{content_hash}",
            source_batch_id=source_batch_id, exchange_ts=trigger_exchange_ts,
            payload={
                **asdict(result),
                "window_minutes": required_bars * 5,
                "strategy_content_hash": content_hash,
                "round_trip_executable": round_trip_executable,
                "round_trip_reason": round_trip_reason,
                "round_trip_fee_bps": round_trip_fee_bps,
                "net_return_after_costs_pct": net_return_after_costs_pct,
                "paired_entry_event_id": entry_event["event_id"] if entry_event else None,
                "paired_exit_event_id": (
                    f"synthetic-exit:{signal_id}:{required_bars}bars"
                    if round_trip_executable else None
                ),
                "execution_authorized_snapshot": False,
            },
        )
        return {
            "evaluation": asdict(result),
            "event_id": event_id,
            "event_written": written,
            "round_trip_executable": round_trip_executable,
            "round_trip_reason": round_trip_reason,
            "net_return_after_costs_pct": net_return_after_costs_pct,
            "exit_execution": asdict(exit_execution) if exit_execution else None,
            "exit_event_written": exit_event_written,
            "exit_event_persisted": bool(round_trip_executable),
        }

    def advance(
        self, *, identity: CB5MState,
        bond_bars: Sequence[Mapping[str, Any]],
        stock_bars: Sequence[Mapping[str, Any]],
        underlying_code: str | None,
        session_state: str,
        calendar_verified: bool,
        server_risk_assessment: Mapping[str, Any],
        now_utc: datetime,
        pool_tier: str,
        premium_pct: float | None,
        st_or_delist_risk: bool | None,
        call_status: str | None,
        liquidity_gate: str | None,
        best_bid: float | None = None,
        best_ask: float | None = None,
        available_quote_notional: float | None = None,
    ) -> dict[str, Any]:
        config, content_hash = self._state_service.get_strategy_config(identity)
        evaluated = evaluate_cb5m_features(
            bond_bars=bond_bars, stock_bars=stock_bars,
            underlying_code=underlying_code, session_state=session_state,
            calendar_verified=calendar_verified,
            risk_assessment=server_risk_assessment, now_utc=now_utc,
            strategy_config=config, pool_tier=pool_tier,
            premium_pct=premium_pct, st_or_delist_risk=st_or_delist_risk,
            call_status=call_status, liquidity_gate=liquidity_gate,
        )
        observation = evaluated.observation
        event_ts = evaluated.exchange_ts
        batch_id = evaluated.source_batch_id
        candidate_bar = bond_bars[-1] if bond_bars else {}
        if event_ts is None and isinstance(candidate_bar, Mapping) and candidate_bar.get("exchange_ts"):
            raw_event_ts = candidate_bar.get("exchange_ts")
            try:
                event_ts = raw_event_ts if isinstance(raw_event_ts, datetime) else datetime.fromisoformat(str(raw_event_ts).replace("Z", "+00:00"))
                if event_ts.tzinfo is None or event_ts.utcoffset() is None:
                    event_ts = None
                else:
                    event_ts = event_ts.astimezone(timezone.utc)
            except (TypeError, ValueError):
                event_ts = None
        if batch_id is None and isinstance(candidate_bar, Mapping):
            batch_id = candidate_bar.get("source_batch_id")
        signal_id = self._id(
            identity.scope_id, identity.strategy_id, identity.strategy_version,
            identity.symbol, pool_tier,
            event_ts.isoformat() if event_ts else observation.bar_timestamp.isoformat(),
        )
        stock_candidate_bar = stock_bars[-1] if stock_bars else {}
        bar_fingerprint = self._id(
            candidate_bar.get("exchange_ts"), candidate_bar.get("open"),
            candidate_bar.get("high"), candidate_bar.get("low"),
            candidate_bar.get("close"), candidate_bar.get("volume"),
            candidate_bar.get("source_provider"), candidate_bar.get("time_semantics"),
            stock_candidate_bar.get("exchange_ts"), stock_candidate_bar.get("open"),
            stock_candidate_bar.get("high"), stock_candidate_bar.get("low"),
            stock_candidate_bar.get("close"), stock_candidate_bar.get("volume"),
            stock_candidate_bar.get("source_provider"), stock_candidate_bar.get("time_semantics"),
        ) if candidate_bar else None
        prior_events = self._ledger.list_events(signal_id=signal_id, limit=20)
        prior_bar_event = next((
            row for row in prior_events
            if row.get("event_type") in {"SIGNAL", "PROVIDER_CANDIDATE"}
        ), None)
        prior_fingerprint = (
            (prior_bar_event.get("payload") or {}).get("bar_fingerprint")
            if prior_bar_event else None
        )
        if prior_fingerprint and bar_fingerprint and prior_fingerprint != bar_fingerprint:
            raise ValueError("CB5M_BAR_IDENTITY_CONTENT_CONFLICT")
        persisted_transition = False
        transition_payload: dict[str, Any] = {
            "decision": "UNKNOWN" if observation.quality.value == "UNKNOWN" else "BLOCKED",
            "reason_code": list(evaluated.blocked_reasons),
            "phase": None,
        }
        if observation.completed and observation.quality.value == "VALID":
            result = self._state_service.advance(
                identity, observation,
                event_metadata={
                    "source_batch_id": batch_id,
                    "exchange_ts": event_ts.isoformat() if event_ts else None,
                    "pool_tier": pool_tier,
                    "features": dict(evaluated.features),
                    "freshness_status": evaluated.freshness_status,
                    "data_completeness": evaluated.data_completeness,
                    "risk_gate_result": observation.risk_gate.value,
                },
            )
            persisted_transition = result.persisted
            transition_payload = {
                "decision": result.transition.decision,
                "reason_code": result.transition.reason_code,
                "phase": result.state.phase.value,
                "revision": result.revision,
                "triggered": result.transition.triggered,
                "breakout_bar_low_5m": result.state.breakout_low,
                "strategy_content_hash": result.strategy_content_hash,
            }
        candidate_unverified = bool(candidate_bar) and (
            candidate_bar.get("time_semantics") != "EXCHANGE_EVENT"
            or candidate_bar.get("provider_contract_status") != "VERIFIED"
        )
        if candidate_unverified:
            # Keep vendor candidates in the existing append-only ledger without
            # misclassifying them as strategy SIGNAL events.
            signal_event = False
            self._ledger.append_event(
                event_id="candidate:" + signal_id, event_type="PROVIDER_CANDIDATE",
                signal_id=signal_id, pool_tier=pool_tier,
                strategy_version=f"{identity.strategy_version}:{content_hash}",
                source_batch_id=batch_id, exchange_ts=event_ts,
                payload={
                    "symbol": identity.symbol,
                    "underlying_code": underlying_code,
                    "bar_fingerprint": bar_fingerprint,
                    "time_semantics": candidate_bar.get("time_semantics"),
                    "provider_contract_status": candidate_bar.get("provider_contract_status"),
                    "source_provider": candidate_bar.get("source_provider"),
                    "provider_contract_version": candidate_bar.get("provider_contract_version"),
                    "ingested_ts": candidate_bar.get("ingested_ts"),
                    "blocked_reasons": list(evaluated.blocked_reasons),
                    "feature_evaluation_wired": False,
                    "live_signal_eligible": False,
                    "execution_authorized_snapshot": False,
                },
            )
        elif event_ts is not None:
            signal_event = self._ledger.append_event(
                event_id="signal:" + signal_id, event_type="SIGNAL",
                signal_id=signal_id, pool_tier=pool_tier,
                strategy_version=f"{identity.strategy_version}:{content_hash}",
                source_batch_id=batch_id, exchange_ts=event_ts,
                payload={
                    **transition_payload,
                    "symbol": identity.symbol,
                    "underlying_code": underlying_code,
                    "freshness_status": evaluated.freshness_status,
                    "data_completeness": evaluated.data_completeness,
                    "risk_gate_result": observation.risk_gate.value,
                    "blocked_reasons": list(evaluated.blocked_reasons),
                    "features": dict(evaluated.features),
                    "ref_entry_price": observation.close,
                    "breakout_bar_low_5m": transition_payload.get("breakout_bar_low_5m"),
                    "bar_fingerprint": bar_fingerprint,
                    "time_semantics": candidate_bar.get("time_semantics") if candidate_bar else None,
                    "provider_contract_status": candidate_bar.get("provider_contract_status") if candidate_bar else None,
                    "execution_authorized_snapshot": False,
                },
            )
        else:
            signal_event = False

        synthetic_execution = None
        execution_event_written = False
        if transition_payload.get("triggered"):
            cost_configured = all(value is not None for value in (
                config.shadow_extra_slippage_bps,
                config.shadow_fee_bps_per_side,
                config.shadow_minimum_notional,
            ))
            if cost_configured:
                synthetic_execution = simulate_synthetic_execution(
                    side="BUY", best_bid=best_bid, best_ask=best_ask,
                    reference_price=float(observation.close),
                    extra_slippage_bps=float(config.shadow_extra_slippage_bps),
                    fee_bps_per_side=float(config.shadow_fee_bps_per_side),
                    available_notional=available_quote_notional,
                    minimum_notional=float(config.shadow_minimum_notional),
                )
                execution_payload = {
                    **asdict(synthetic_execution),
                    "minimum_notional": float(config.shadow_minimum_notional),
                    "quote_snapshot": {
                        "best_bid": best_bid, "best_ask": best_ask,
                        "available_notional": available_quote_notional,
                        "reference_close": observation.close,
                    },
                }
            else:
                synthetic_execution = SyntheticExecution(
                    side="BUY", reference_price=float(observation.close),
                    synthetic_price=float(observation.close), spread_bps=0.0,
                    slippage_bps=0.0, fee_bps=0.0, all_in_cost_bps=0.0,
                    executable=False, reason_code="VERSIONED_EXECUTION_COST_CONFIG_MISSING",
                )
                execution_payload = {
                    **asdict(synthetic_execution),
                    "minimum_notional": None,
                    "quote_snapshot": {
                        "best_bid": best_bid, "best_ask": best_ask,
                        "available_notional": available_quote_notional,
                        "reference_close": observation.close,
                    },
                }
            execution_event_written = self._ledger.append_event(
                event_id="synthetic-execution:" + signal_id,
                event_type="SYNTHETIC_EXECUTION", signal_id=signal_id,
                pool_tier=pool_tier,
                strategy_version=f"{identity.strategy_version}:{content_hash}",
                source_batch_id=batch_id, exchange_ts=event_ts,
                payload={
                    **execution_payload,
                    "execution_leg": "ENTRY",
                    "execution_authorized_snapshot": False,
                    "real_order_sent": False,
                },
            )

        replay_tasks_scheduled = 0
        replay_schedule_errors: list[str] = []
        if transition_payload.get("triggered") and self._replay_tasks is not None:
            breakout_low = transition_payload.get("breakout_bar_low_5m")
            if observation.close is None or breakout_low is None or event_ts is None:
                replay_schedule_errors.append("TRIGGER_REPLAY_IDENTITY_INCOMPLETE")
            else:
                for window_bars in (3, 6):
                    try:
                        if self._replay_tasks.enqueue(
                            signal_id=signal_id, pool_tier=pool_tier,
                            strategy_id=identity.strategy_id,
                            strategy_version=identity.strategy_version,
                            symbol=identity.symbol, scope_id=identity.scope_id,
                            window_bars=window_bars, source_batch_id=batch_id,
                            trigger_exchange_ts=event_ts,
                            entry_price=float(observation.close),
                            breakout_bar_low=float(breakout_low),
                        ):
                            replay_tasks_scheduled += 1
                    except Exception as exc:
                        replay_schedule_errors.append(
                            f"{window_bars}BAR:{type(exc).__name__}:{exc}"[:500]
                        )
                        self._ledger.append_event(
                            event_id=f"replay-schedule-error:{signal_id}:{window_bars}bars",
                            event_type="EVALUATION", signal_id=signal_id,
                            pool_tier=pool_tier,
                            strategy_version=f"{identity.strategy_version}:{content_hash}",
                            source_batch_id=batch_id, exchange_ts=event_ts,
                            payload={
                                "status": "REPLAY_SCHEDULE_FAILED",
                                "window_bars": window_bars,
                                "reason": replay_schedule_errors[-1],
                                "completed": False,
                                "execution_authorized_snapshot": False,
                            },
                        )

        return {
            "mode": "SHADOW",
            "order_submission": False,
            "execution_authorized_snapshot": False,
            "signal_id": signal_id,
            "signal_event_written": signal_event,
            "transition_persisted": persisted_transition,
            "transition": transition_payload,
            "synthetic_execution": asdict(synthetic_execution) if synthetic_execution else None,
            "synthetic_execution_event_written": execution_event_written,
            "replay_tasks_scheduled": replay_tasks_scheduled,
            "replay_schedule_errors": replay_schedule_errors,
            "freshness_status": evaluated.freshness_status,
            "data_completeness": evaluated.data_completeness,
            "risk_gate_result": observation.risk_gate.value,
            "blocked_reasons": list(evaluated.blocked_reasons),
            "source_batch_id": batch_id,
            "exchange_ts": event_ts.isoformat() if event_ts else None,
        }


__all__ = ["CB5MShadowPipeline"]
