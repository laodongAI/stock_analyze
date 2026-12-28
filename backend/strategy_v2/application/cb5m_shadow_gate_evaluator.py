"""Per-pool CB5M Shadow Gate report; missing evidence never passes a gate."""
from __future__ import annotations

from datetime import datetime
from math import isfinite
from statistics import median
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_POOLS = ("LINKAGE_CORE", "SPECULATIVE_GAMBLE")


def _finite_metric(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) else None


def _safe_pct(value: Any) -> float | None:
    number = _finite_metric(value)
    return number if number is not None and 0.0 <= number <= 100.0 else None


def _percentile(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _parse_exchange_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        return None
    return stamp.astimezone(_SHANGHAI)


def evaluate_cb5m_shadow_gate(events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Evaluate sample, session-window, stale-leak, audit and available outcome evidence.

    Sample requirement preserves the agreed OR: 10 distinct trading days OR 150
    triggered signals, but both required intraday windows must be represented.
    Profitability is NOT_EVALUABLE until a paired synthetic exit/fill exists.
    """
    reports: dict[str, Any] = {}
    for pool in _POOLS:
        pool_events = [row for row in events if row.get("pool_tier") == pool]
        signals = [row for row in pool_events if row.get("event_type") == "SIGNAL"]
        evaluations = [row for row in pool_events if row.get("event_type") == "EVALUATION"]
        triggered = [
            row for row in signals
            if bool((row.get("payload") or {}).get("triggered"))
        ]
        valid_triggered = [
            row for row in triggered
            if (row.get("payload") or {}).get("freshness_status") == "FRESH"
            and (row.get("payload") or {}).get("data_completeness") == "FULL"
            and (row.get("payload") or {}).get("risk_gate_result") == "PASS"
            and bool(row.get("source_batch_id"))
            and _parse_exchange_ts(row.get("exchange_ts")) is not None
        ]
        stamps = [_parse_exchange_ts(row.get("exchange_ts")) for row in valid_triggered]
        dated = [stamp for stamp in stamps if stamp is not None]
        trading_days = {stamp.date().isoformat() for stamp in dated}
        morning = any(
            stamp.hour == 9 and 45 <= stamp.minute <= 59
            or stamp.hour == 10 and stamp.minute <= 30
            for stamp in dated
        )
        afternoon = any(
            stamp.hour == 13 and 30 <= stamp.minute <= 59
            or stamp.hour == 14 and stamp.minute <= 30
            for stamp in dated
        )
        stale_leaks = sum(
            1 for row in triggered
            if (row.get("payload") or {}).get("freshness_status")
            in {"UNKNOWN", "STALE_ALERT", "REPLAY_STUCK"}
        )
        traceable = sum(
            1 for row in signals
            if bool(row.get("source_batch_id"))
            and _parse_exchange_ts(row.get("exchange_ts")) is not None
        )
        traceability_pct = (
            traceable * 100.0 / len(signals) if signals else 0.0
        )
        hard_filter_values = [
            _safe_pct((row.get("payload") or {}).get("hard_filter_coverage_pct"))
            for row in signals
        ]
        # Missing/invalid coverage on even one signal is a coverage gap, not
        # permission to calculate 100% from the subset that reported a value.
        hard_filter_coverage = (
            min(hard_filter_values)
            if signals and all(value is not None for value in hard_filter_values)
            else None
        )
        eval_payloads = [row.get("payload") or {} for row in evaluations]
        completed_eval_payloads = [
            row for row in eval_payloads if row.get("completed") is True
        ]
        allowed_false_types = {"NONE", "STRUCT", "FADE", "NO_FOLLOW"}
        false_types = [
            row.get("false_breakout_type") for row in completed_eval_payloads
            if row.get("false_breakout_type") in allowed_false_types
        ]
        false_breakout_unclassified = len(completed_eval_payloads) - len(false_types)
        false_breakout_rate = (
            sum(value != "NONE" for value in false_types) * 100.0 / len(completed_eval_payloads)
            if completed_eval_payloads and false_breakout_unclassified == 0 else None
        )
        false_breakout_counts = {
            kind: sum(value == kind for value in false_types)
            for kind in ("STRUCT", "FADE", "NO_FOLLOW")
        }
        completed_evaluations = [
            payload for payload in eval_payloads if payload.get("completed") is True
        ]
        mfe30 = [
            value for payload in completed_evaluations
            if (value := _finite_metric(payload.get("mfe_30m_pct"))) is not None
        ]
        mae30 = [
            value for payload in completed_evaluations
            if (value := _finite_metric(payload.get("mae_30m_pct"))) is not None
        ]
        sample_ok = len(trading_days) >= 10 or len(valid_triggered) >= 150
        windows_ok = morning and afternoon
        stale_ok = stale_leaks == 0
        audit_ok = bool(signals) and traceability_pct == 100.0
        hard_filter_ok = hard_filter_coverage is not None and hard_filter_coverage >= 99.0
        # Economics are derived from immutable, linked entry/exit execution
        # events. Never trust a free-standing return number in an evaluation row.
        executions_by_id = {
            str(row.get("event_id")): row
            for row in pool_events
            if row.get("event_type") == "SYNTHETIC_EXECUTION"
            and row.get("event_id")
        }
        round_trip_returns: list[float] = []
        gross_returns: list[float] = []
        round_trip_spreads: list[float] = []
        round_trip_slippage: list[float] = []
        round_trip_fees: list[float] = []
        paired_round_trip_ids: list[str] = []
        for evaluation in evaluations:
            payload = evaluation.get("payload") or {}
            if payload.get("completed") is not True or payload.get("round_trip_executable") is not True:
                continue
            entry_id = payload.get("paired_entry_event_id")
            exit_id = payload.get("paired_exit_event_id")
            entry_event = executions_by_id.get(str(entry_id)) if entry_id else None
            exit_event = executions_by_id.get(str(exit_id)) if exit_id else None
            if not entry_event or not exit_event:
                continue
            if any(row.get("signal_id") != evaluation.get("signal_id")
                   or row.get("pool_tier") != pool
                   or not row.get("source_batch_id")
                   for row in (entry_event, exit_event)):
                continue
            entry_ts = _parse_exchange_ts(entry_event.get("exchange_ts"))
            exit_ts = _parse_exchange_ts(exit_event.get("exchange_ts"))
            if entry_ts is None or exit_ts is None or exit_ts <= entry_ts:
                continue
            if (entry_event.get("strategy_version") != exit_event.get("strategy_version")
                    or evaluation.get("strategy_version") != entry_event.get("strategy_version")):
                continue
            entry = entry_event.get("payload") or {}
            exit_fill = exit_event.get("payload") or {}
            if (entry.get("side") != "BUY" or exit_fill.get("side") != "SELL"
                    or exit_fill.get("execution_leg") != "EXIT"
                    or exit_fill.get("paired_entry_event_id") != entry_id
                    or entry.get("executable") is not True
                    or exit_fill.get("executable") is not True):
                continue
            try:
                entry_price = float(entry["synthetic_price"])
                exit_price = float(exit_fill["synthetic_price"])
                entry_fee = float(entry["fee_bps"])
                exit_fee = float(exit_fill["fee_bps"])
                spread_cost = float(entry["spread_bps"]) + float(exit_fill["spread_bps"])
                slippage_cost = float(entry["slippage_bps"]) + float(exit_fill["slippage_bps"])
                values = (entry_price, exit_price, entry_fee, exit_fee,
                          spread_cost, slippage_cost)
                if (not all(isfinite(value) for value in values)
                        or entry_price <= 0 or exit_price <= 0
                        or min(entry_fee, exit_fee, spread_cost, slippage_cost) < 0):
                    continue
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            gross_return = (exit_price / entry_price - 1.0) * 100.0
            net_return = gross_return - (entry_fee + exit_fee) / 100.0
            # If the evaluation carries a cached result, require it to agree
            # with the independently reconstructed immutable fills.
            cached_net = payload.get("net_return_after_costs_pct")
            if cached_net is not None:
                try:
                    if not isfinite(float(cached_net)) or abs(float(cached_net) - net_return) > 1e-6:
                        continue
                except (TypeError, ValueError, OverflowError):
                    continue
            round_trip_returns.append(net_return)
            gross_returns.append(gross_return)
            round_trip_spreads.append(spread_cost)
            round_trip_slippage.append(slippage_cost)
            round_trip_fees.append(entry_fee + exit_fee)
            paired_round_trip_ids.append(str(evaluation.get("event_id") or ""))

        round_trip_count = len(round_trip_returns)
        win_count = sum(value > 0 for value in round_trip_returns)
        loss_count = sum(value < 0 for value in round_trip_returns)
        win_rate = win_count * 100.0 / round_trip_count if round_trip_count else None
        expectancy = sum(round_trip_returns) / round_trip_count if round_trip_count else None
        economics_status = (
            "CALCULATED_PENDING_VERSIONED_THRESHOLDS"
            if round_trip_count else "NOT_EVALUABLE"
        )
        gate_checks = {
            "sample_threshold": sample_ok,
            "morning_window_coverage": morning,
            "afternoon_window_coverage": afternoon,
            "stale_leak_zero": stale_ok,
            "audit_traceability_100pct": audit_ok,
            "hard_filter_coverage_ge_99pct": hard_filter_ok,
            "false_breakout_classification_complete": (
                bool(completed_eval_payloads) and false_breakout_unclassified == 0
            ),
            # A paired sample enables reporting, but acceptance must remain
            # blocked until profitability thresholds are versioned in strategy data.
            "slippage_adjusted_economics_calculated": round_trip_count > 0,
            "slippage_adjusted_economics": False,
        }
        passed = all(gate_checks.values())
        reports[pool] = {
            "pool_tier": pool,
            "status": "PASS" if passed else "PENDING_OR_BLOCKED",
            "signal_count": len(signals),
            "triggered_signal_count": len(triggered),
            "valid_triggered_signal_count": len(valid_triggered),
            "distinct_exchange_trading_days": len(trading_days),
            "sample_threshold_rule": "10 trading days OR 150 triggered signals",
            "morning_window_covered": morning,
            "afternoon_window_covered": afternoon,
            "stale_leak_cnt": stale_leaks,
            "audit_traceability_pct": traceability_pct,
            "hard_filter_coverage_pct": hard_filter_coverage,
            "false_breakout_rate_pct": false_breakout_rate,
            "false_breakout_counts": false_breakout_counts,
            "false_breakout_unclassified_count": false_breakout_unclassified,
            "mfe_30m_p50_pct": median(mfe30) if mfe30 else None,
            "mfe_30m_p25_pct": _percentile(mfe30, 0.25),
            "mae_30m_p50_pct": median(mae30) if mae30 else None,
            "mae_30m_p90_pct": _percentile(mae30, 0.90),
            "slippage_adjusted_economics_status": economics_status,
            "slippage_adjusted_win_rate_pct": win_rate,
            "expectancy_after_costs_pct": expectancy,
            # Synthetic execution prices already embed half-spread and modeled
            # slippage. This is before fees, not a raw market-price gross return.
            "expectancy_before_fees_after_spread_slippage_pct": (
                sum(gross_returns) / round_trip_count if round_trip_count else None
            ),
            "gross_expectancy_after_spread_slippage_pct": (
                sum(gross_returns) / round_trip_count if round_trip_count else None
            ),
            "average_round_trip_spread_bps": (
                sum(round_trip_spreads) / round_trip_count if round_trip_count else None
            ),
            "average_round_trip_slippage_bps": (
                sum(round_trip_slippage) / round_trip_count if round_trip_count else None
            ),
            "average_round_trip_fee_bps": (
                sum(round_trip_fees) / round_trip_count if round_trip_count else None
            ),
            "round_trip_win_count": win_count,
            "round_trip_loss_count": loss_count,
            "round_trip_sample_count": round_trip_count,
            "paired_evaluation_event_ids": paired_round_trip_ids,
            "economics_missing_reason": (
                "VERSIONED_ECONOMIC_THRESHOLDS_REQUIRED" if round_trip_count
                else "PAIRED_SYNTHETIC_ENTRY_EXIT_FILL_EVIDENCE_REQUIRED"
            ),
            "gate_checks": gate_checks,
            "missing_evidence": [
                key for key, value in gate_checks.items() if not value
            ],
        }
    return {
        "mode": "SHADOW",
        "order_submission": False,
        "overall_status": "PASS" if all(row["status"] == "PASS" for row in reports.values()) else "PENDING_OR_BLOCKED",
        "pools": reports,
    }


__all__ = ["evaluate_cb5m_shadow_gate"]
