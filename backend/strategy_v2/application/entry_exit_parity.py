"""Same-snapshot parity adapters for the native V2 buy/sell state machines.

The V1 oracle is the production StrategySet rule engine and Session exit path.
The V2 oracle is entry_exit_evaluators; no wrapper reuses V1 decisions as V2.
"""
from __future__ import annotations

from typing import Any, Mapping

import pandas as pd

from backend.stock_analysis.strategy_set_engine import CodeData, Position, Session
from backend.stock_analysis.strategy_set_presets import StrategySet
from backend.stock_analysis.strategy_set_rules import RuleParams
from backend.strategy_v2.application.entry_exit_evaluators import (
    evaluate_entry_state,
    evaluate_exit_state,
)
from backend.strategy_v2.application.strategy_domain_parity import compare_strategy_domain
from backend.domains.strategy.sell_policy import compile_sell_policy


def _v1_buy(payload: Mapping[str, Any]) -> dict[str, Any]:
    preset = StrategySet.from_definition(dict(payload["v1"]["strategy_definition"]))
    params = RuleParams.from_dict(dict(payload["v1"]["parameters"]))
    if params.to_dict() != preset.rules.to_dict():
        raise ValueError("V1 buy parameters do not match the frozen StrategySet definition")
    frame = pd.DataFrame(payload["v1"]["decision_frame"])
    if frame.empty:
        raise ValueError("V1 buy parity requires a non-empty decision_frame")
    row_index = int(payload["v1"].get("row_index", len(frame) - 1))
    if row_index < 0 or row_index >= len(frame):
        raise ValueError("V1 buy parity row_index is out of range")
    signals = __import__(
        "backend.stock_analysis.strategy_set_rules", fromlist=["rule_signals"]
    ).rule_signals(frame, params)
    stage = int(payload["state"].get("filled_stage", 0))
    if stage not in (0, 1, 2):
        return {"action": "HOLD", "stage": stage, "reason_code": "ENTRY_TRANCHES_COMPLETE"}
    signal_key = ("t1", "t2", "t3")[stage]
    if not bool(signals[signal_key][row_index]):
        return {"action": "HOLD", "stage": stage, "reason_code": f"ENTRY_STAGE_{stage + 1}_NOT_CONFIRMED"}
    if not bool(signals["gate_ok"][row_index]):
        return {"action": "HOLD", "stage": stage, "reason_code": "MARKET_GATE_BLOCKED"}
    if stage == 0 and not bool(signals["time_ok"][row_index]):
        return {"action": "HOLD", "stage": stage, "reason_code": "OUTSIDE_ENTRY_TIME"}
    ratio, label = params.tranches[stage]
    cumulative = sum(float(item[0]) for item in params.tranches[: stage + 1])
    return {
        "action": "BUY", "stage": stage,
        "reason_code": f"ENTRY_STAGE_{stage + 1}_CONFIRMED",
        "tranche_ratio": float(ratio),
        "target_position_pct": round(cumulative * 100, 6),
        "tranche_label": str(label),
    }


def _v2_buy(payload: Mapping[str, Any]) -> dict[str, Any]:
    result = evaluate_entry_state(
        payload["v2"]["contract"], payload["v2"]["features"],
        {"filled_stage": int(payload["state"].get("filled_stage", 0))},
    )
    return {
        "action": str(result.get("action")),
        "stage": int(result.get("filled_stage", payload["state"].get("filled_stage", 0))),
        "reason_code": str(result.get("reason_code") or ""),
        **({"tranche_ratio": float(result["tranche_ratio"])} if "tranche_ratio" in result else {}),
        **({"target_position_pct": float(result["target_position_pct"])} if "target_position_pct" in result else {}),
        **({"tranche_label": str(result["tranche_label"])} if "tranche_label" in result else {}),
    }


def _v1_sell(payload: Mapping[str, Any]) -> dict[str, Any]:
    definition = dict(payload["v1"]["strategy_definition"])
    preset = StrategySet.from_definition(definition)
    sell_policy_raw = payload["v1"].get("sell_policy")
    sell_policy = compile_sell_policy({"macd_exit_policy": dict(sell_policy_raw)}) if sell_policy_raw else None
    session = Session(preset, int(payload["v1"].get("version", 1)), source="parity", sell_policy=sell_policy)
    frame = pd.DataFrame(payload["v1"]["decision_frame"])
    if frame.empty:
        raise ValueError("V1 sell parity requires a non-empty decision_frame")
    row_index = int(payload["v1"].get("row_index", len(frame) - 1))
    if row_index < 0 or row_index >= len(frame):
        raise ValueError("V1 sell parity row_index is out of range")
    row = frame.iloc[row_index]
    close = float(row["close"])
    average = float(payload["state"]["average_entry_price"])
    position = Position(
        code=str(payload["symbol"]), trade_id="parity-position",
        quantity=int(payload["state"].get("quantity", 100)),
        amount=average * int(payload["state"].get("quantity", 100)),
        total_entered=int(payload["state"].get("quantity", 100)),
        total_entry_cost=average * int(payload["state"].get("quantity", 100)),
        bars_held=int(payload["state"].get("hold_bars", 0)),
        macd_first_exit_done=bool(payload["state"].get("first_exit_done", False)),
        macd_peak_after_first_exit=float(payload["state"].get("peak_after_first_exit", 0.0)),
    )
    data = CodeData(code=str(payload["symbol"]), frame=frame)
    reason, detail = session._exit_reason(data, row_index, position, close, pd.Timestamp(row["dt"]))
    if not reason:
        return {"action": "HOLD", "reason_code": "EXIT_RULES_NOT_TRIGGERED"}
    fraction = detail.get("exit_fraction")
    action = "REDUCE" if fraction is not None and fraction != "all" else "EXIT"
    ratio = (
        1.0 if fraction in (None, "all") else
        0.5 if fraction == "half" else
        float(fraction)
    )
    exit_kind = str(detail.get("exit_kind") or "V1_EXIT_SIGNAL")
    reason_codes = {
        "stop_loss": "HARD_STOP",
        "take_profit": "TAKE_PROFIT",
        "force_exit": "FORCE_EXIT_TIME",
        "index_green": "INDEX_GREEN_EXIT" if action == "EXIT" else "INDEX_GREEN_REDUCE",
        "rule_sell": "KDJ_TOP_MACD_GREEN_BREAK",
        "max_hold": "MAX_HOLD_BARS",
        "habit_late": "PRIOR_DAY_LATE_SELLOFF",
        "habit_morning": "PRIOR_DAY_MORNING_HIGH",
        "macd_first_partial": "MACD_FIRST_EXIT_PARTIAL",
        "macd_trend_confirmed": "MACD_30M_TREND_CONFIRMED",
        "macd_break_even_protection": "MACD_BREAK_EVEN_PROTECTION",
        "macd_trailing_protection": "MACD_TRAILING_PROTECTION",
    }
    return {
        "action": action,
        "reason_code": reason_codes.get(exit_kind, exit_kind.upper()),
        "exit_ratio": ratio,
    }


def _v2_sell(payload: Mapping[str, Any]) -> dict[str, Any]:
    state = {
        "has_position": True,
        "unrealized_pnl_pct": float(payload["state"]["unrealized_pnl_pct"]),
        "hold_bars": int(payload["state"].get("hold_bars", 0)),
        "avg_entry_price": float(payload["state"]["average_entry_price"]),
        "first_exit_done": bool(payload["state"].get("first_exit_done", False)),
        "peak_after_first_exit": float(payload["state"].get("peak_after_first_exit", 0.0)),
    }
    result = evaluate_exit_state(
        payload["v2"]["contract"], payload["v2"]["features"], state,
    )
    return {
        "action": str(result.get("action")),
        "reason_code": str(result.get("reason_code") or ""),
        "exit_ratio": float(result.get("exit_ratio", 1.0)) if result.get("action") in {"EXIT", "REDUCE"} else 0.0,
    }


def _validate_case(case: Mapping[str, Any], domain: str) -> None:
    if not isinstance(case, Mapping) or not case.get("snapshot_id"):
        raise ValueError(f"{domain} parity requires a frozen snapshot_id")
    if not case.get("symbol"):
        raise ValueError(f"{domain} parity requires a symbol")
    for side in ("v1", "v2"):
        if not isinstance(case.get(side), Mapping):
            raise ValueError(f"{domain} parity requires {side} inputs")
    if not isinstance(case.get("state"), Mapping):
        raise ValueError(f"{domain} parity requires one shared position state")
    if not isinstance(case["v1"].get("decision_frame"), list):
        raise ValueError("V1 decision_frame must be a frozen list of rows")
    if not isinstance(case["v2"].get("features"), Mapping):
        raise ValueError("V2 features must be a point-in-time feature mapping")


def run_buy_state_parity(case: Mapping[str, Any]) -> dict[str, Any]:
    """Compare V1 rule-stage decisions with native V2 entry state on one snapshot."""
    _validate_case(case, "buy")
    payload = dict(case)
    payload["state"] = {**dict(case["state"]), "filled_stage": int(case["state"].get("filled_stage", 0))}
    result = compare_strategy_domain(
        "buy", inputs=payload, v1_runner=_v1_buy, v2_runner=_v2_buy,
    )
    result["acceptance_scope"] = "entry_stage_trigger_and_tranche_target"
    result["position_sizing_or_fill_claimed_equivalent"] = False
    return result


def run_sell_state_parity(case: Mapping[str, Any]) -> dict[str, Any]:
    """Compare the production V1 Session exit path with native V2 exit state."""
    _validate_case(case, "sell")
    payload = dict(case)
    result = compare_strategy_domain(
        "sell", inputs=payload, v1_runner=_v1_sell, v2_runner=_v2_sell,
    )
    result["acceptance_scope"] = "exit_action_reason_category_and_exit_ratio"
    result["order_lifecycle_or_fill_claimed_equivalent"] = False
    return result


__all__ = ["run_buy_state_parity", "run_sell_state_parity"]
