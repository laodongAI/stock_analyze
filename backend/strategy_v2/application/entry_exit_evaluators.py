"""Deterministic V2 entry/exit evaluators over completed point-in-time features.

These evaluators intentionally reject PRE decisions until a separately versioned
forming-15m feature contract is available. They preserve the V1 rule parameters,
but are not declared behaviorally equivalent until parity reports prove it.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Mapping


class EvaluationInputError(ValueError):
    pass


def _number(features: Mapping[str, Any], key: str) -> float:
    meta = features.get("__meta__", {})
    validity = meta.get("feature_validity", {}) if isinstance(meta, Mapping) else {}
    freshness = meta.get("feature_fresh", {}) if isinstance(meta, Mapping) else {}
    warmup = meta.get("feature_warmup_complete", {}) if isinstance(meta, Mapping) else {}
    if (not isinstance(validity, Mapping) or validity.get(key) is not True
            or not isinstance(freshness, Mapping) or freshness.get(key) is not True
            or not isinstance(warmup, Mapping) or warmup.get(key) is not True):
        raise EvaluationInputError(f"feature_quality_not_valid:{key}")
    value = features.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
        raise EvaluationInputError(f"missing_or_invalid:{key}")
    return float(value)


def _text(features: Mapping[str, Any], key: str) -> str:
    meta = features.get("__meta__", {})
    validity = meta.get("feature_validity", {}) if isinstance(meta, Mapping) else {}
    freshness = meta.get("feature_fresh", {}) if isinstance(meta, Mapping) else {}
    warmup = meta.get("feature_warmup_complete", {}) if isinstance(meta, Mapping) else {}
    if (not isinstance(validity, Mapping) or validity.get(key) is not True
            or not isinstance(freshness, Mapping) or freshness.get(key) is not True
            or not isinstance(warmup, Mapping) or warmup.get(key) is not True):
        raise EvaluationInputError(f"feature_quality_not_valid:{key}")
    value = features.get(key)
    if not isinstance(value, str) or not value:
        raise EvaluationInputError(f"missing_or_invalid:{key}")
    return value


def _state_number(state: Mapping[str, Any], key: str) -> float:
    value = state.get(key)
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(float(value))):
        raise EvaluationInputError(f"missing_or_invalid_state:{key}")
    return float(value)


def _quality(features: Mapping[str, Any]) -> None:
    meta = features.get("__meta__")
    if not isinstance(meta, Mapping) or meta.get("closed_bar") is not True:
        raise EvaluationInputError("completed_bar_proof_missing")
    if meta.get("fresh") is not True or meta.get("validity") not in {"valid", "partial"} or meta.get("warmup_complete") is not True:
        raise EvaluationInputError("feature_quality_blocked")
    for key in ("source", "source_revision", "price_basis", "timeframe", "bar_timestamp", "as_of"):
        if not isinstance(meta.get(key), str) or not meta[key]:
            raise EvaluationInputError(f"feature_provenance_missing:{key}")
    try:
        bar_stamp = datetime.fromisoformat(meta["bar_timestamp"].replace("Z", "+00:00"))
        as_of_stamp = datetime.fromisoformat(meta["as_of"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvaluationInputError("feature_timestamp_invalid") from exc
    if bar_stamp.tzinfo is None or as_of_stamp.tzinfo is None or bar_stamp > as_of_stamp:
        raise EvaluationInputError("feature_point_in_time_invalid")
    validity = meta.get("feature_validity")
    if not isinstance(validity, Mapping):
        raise EvaluationInputError("feature_validity_missing")


def _hhmm_minutes(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 2359:
        raise EvaluationInputError("invalid_hhmm_parameter")
    return value // 100 * 60 + value % 100


def evaluate_entry_state(
    contract: Mapping[str, Any],
    features: Mapping[str, Any],
    state: Mapping[str, Any],
) -> dict[str, Any]:
    """Return one tranche decision; stage advances only after confirmed fills."""
    try:
        _quality(features)
        params = contract.get("parameters")
        if not isinstance(params, Mapping):
            raise EvaluationInputError("entry_parameters_missing")
        stage = state.get("filled_stage", 0)
        if not isinstance(stage, int) or isinstance(stage, bool) or stage not in (0, 1, 2):
            raise EvaluationInputError("filled_stage_missing_or_invalid")
        tranches = contract.get("tranches", ((0.2, "试探"), (0.3, "加仓"), (0.5, "满仓")))
        if not isinstance(tranches, (list, tuple)) or len(tranches) != 3:
            raise EvaluationInputError("entry_tranches_invalid")
        if stage == 0 and _text(features, "phase") == "PRE":
            if features.get("__meta__", {}).get("forming_15m") is not True:
                raise EvaluationInputError("pre_forming_15m_proof_missing")
        style = contract.get("entry_style")
        phases = contract.get("phases", [])
        if not isinstance(phases, (list, tuple)):
            raise EvaluationInputError("entry_phases_invalid")
        t1 = t2 = t3 = None
        phase = None
        in_window = None
        time_ok = None
        mod = None
        stock_strong = None
        above_ma = None

        if stage == 0:
            phase = _text(features, "phase")
            mod = _number(features, "mod")
            in_window = phase in phases
            if style == "kdj_node":
                j, j_prev = _number(features, "j15l"), _number(features, "j15l_prev")
                k = _number(features, "k15l")
                low_k = k <= float(params.get("k_bottom_max", 45.0))
                kdj_bottom = j <= float(params.get("j_bottom", 25.0)) and low_k
                kdj_decel = (
                    j <= float(params.get("j_decel", 40.0)) and j < j_prev
                    and (j - j_prev) >= -float(params.get("j_decel_drop", 8.0))
                    and low_k
                )
                t1 = in_window and (kdj_bottom or kdj_decel)
            elif style == "panic_rebound":
                panic_drop = float(params.get("panic_drop_pct", 1.2)) / 100.0
                panic_now = (
                    _number(features, "c15_ret") <= -panic_drop
                    and _number(features, "c15_vr") >= float(params.get("panic_vol_ratio", 2.0))
                )
                panic_prev = (
                    _number(features, "c15_ret_prev") <= -panic_drop
                    and _number(features, "c15_vr_prev") >= float(params.get("panic_vol_ratio", 2.0))
                    and _number(features, "c15_age") <= 10
                )
                j, j_prev = _number(features, "j15l"), _number(features, "j15l_prev")
                t1 = (
                    in_window and (panic_now or panic_prev)
                    and j <= float(params.get("j_bottom", 25.0)) and j >= j_prev
                )
            elif style == "ma_breakout":
                fresh15 = 0 <= _number(features, "c15_age") <= 5
                c15_close = _number(features, "c15_close")
                vol_ok = _number(features, "c15_vr") >= float(params.get("vol_ratio_min", 1.25))
                breakout15 = (
                    fresh15 and c15_close > _number(features, "c15_breakout_high") and vol_ok
                )
                k, d = _number(features, "k15l"), _number(features, "d15l")
                pullback_hold = (
                    _number(features, "low") <= _number(features, "c15_ma5")
                    and _number(features, "close") >= _number(features, "c15_ma5")
                    and k >= d
                )
                t1 = in_window and (breakout15 or pullback_hold)
            elif style == "relative_strength":
                index_available = _number(features, "idx_available") >= 1
                index_turn = (
                    index_available and _number(features, "idx_hist5") > 0
                    and _number(features, "idx_hist5_prev") <= 0
                )
                support = (
                    _number(features, "low") >= _number(features, "c15_low_prev")
                    or _number(features, "close") >= _number(features, "c15_low_prev")
                )
                t1 = (
                    in_window and support and index_turn
                    and _number(features, "idx_day_ret") < 0
                    and (_number(features, "day_ret") - _number(features, "idx_day_ret")) > 0
                )
            elif style == "intraday_habit":
                window = int(params.get("habit_window_minutes", 15))
                afternoon = _hhmm_minutes(1300) <= mod <= _hhmm_minutes(1345)
                habit_buy = (
                    abs(mod - _number(features, "pd_low_mod")) <= window
                    or (_number(features, "pd_pm_rebound_streak") >= 1 and afternoon)
                )
                morning_high = _hhmm_minutes(1030) <= mod <= _hhmm_minutes(1100)
                habit_avoid = (
                    abs(mod - _number(features, "pd_high_mod")) <= window
                    or (_number(features, "pd_morning_high") >= 1 and morning_high)
                )
                j, j_prev = _number(features, "j15l"), _number(features, "j15l_prev")
                k = _number(features, "k15l")
                low_k = k <= float(params.get("k_bottom_max", 45.0))
                kdj_bottom = j <= float(params.get("j_bottom", 25.0)) and low_k
                kdj_decel = (
                    j <= float(params.get("j_decel", 40.0)) and j < j_prev
                    and (j - j_prev) >= -float(params.get("j_decel_drop", 8.0))
                    and low_k
                )
                t1 = in_window and habit_buy and not habit_avoid and (kdj_bottom or kdj_decel)
            elif style == "growth_sync":
                phase_ok = phase in {"AT", "POST"}
                index_available = _number(features, "idx_available") >= 1
                stock_strict = (
                    _number(features, "stk_day_ret") >= 0.01
                    or (_number(features, "stk_hist15") > 0 and _number(features, "stk_ret3") > 0)
                )
                t1 = (
                    in_window and _number(features, "idx_enter_red_vol") > 0
                    and index_available and phase_ok and stock_strict
                    and _number(features, "day_ret") > 0
                )
            else:
                raise EvaluationInputError("unknown_entry_style")
            if params.get("require_stock_entry") is True:
                stock_strong = (
                    (_number(features, "stk_day_ret") > float(params.get("stock_strong_day_ret", 0.0))
                     and _number(features, "stk_ret3") > 0)
                    or _number(features, "stk_hist15") > 0
                )
                t1 = t1 and stock_strong
            if not t1:
                return {
                    "action": "HOLD", "reason_code": "ENTRY_STAGE_1_NOT_CONFIRMED",
                    "evidence": {"t1": False},
                }

        elif stage == 1:
            if style in {"kdj_node", "intraday_habit"}:
                fresh15 = 0 <= _number(features, "c15_age") <= 5
                cj, cj_prev = _number(features, "c15_j"), _number(features, "c15_j_prev")
                ck, ck_prev = _number(features, "c15_k"), _number(features, "c15_k_prev")
                cd, cd_prev = _number(features, "c15_d"), _number(features, "c15_d_prev")
                turn_up = (
                    (cj > cj_prev and ck > ck_prev)
                    or (ck > cd and ck_prev <= cd_prev)
                )
                c15_close = _number(features, "c15_close")
                rebound = (
                    c15_close > _number(features, "c15_open")
                    and c15_close > _number(features, "c15_close_prev")
                )
                vol_ok = _number(features, "c15_vr") >= float(params.get("vol_ratio_min", 1.25))
                bar_up = _number(features, "close") > _number(features, "open")
                t2 = fresh15 and turn_up and rebound and vol_ok and bar_up
            elif style == "panic_rebound":
                c15_age = _number(features, "c15_age")
                panic_drop = float(params.get("panic_drop_pct", 1.2)) / 100.0
                panic_now = (
                    _number(features, "c15_ret") <= -panic_drop
                    and _number(features, "c15_vr") >= float(params.get("panic_vol_ratio", 2.0))
                )
                panic_prev = (
                    _number(features, "c15_ret_prev") <= -panic_drop
                    and _number(features, "c15_vr_prev") >= float(params.get("panic_vol_ratio", 2.0))
                    and c15_age <= 10
                )
                j, j_prev = _number(features, "j15l"), _number(features, "j15l_prev")
                panic_confirm = (
                    j <= float(params.get("j_bottom", 25.0)) and j >= j_prev
                )
                panic_mid = (
                    _number(features, "c15_mid") if panic_now else
                    _number(features, "c15_mid_prev") if panic_prev else
                    _number(features, "prev_close5")
                )
                close = _number(features, "close")
                t2 = (
                    _number(features, "close") > _number(features, "open")
                    and _number(features, "vr5") >= float(params.get("panic_confirm_vol_ratio", 1.5))
                    and panic_confirm
                    and (close >= panic_mid if (panic_now or panic_prev) else close > _number(features, "prev_close5"))
                )
            else:
                close, open_price = _number(features, "close"), _number(features, "open")
                t2 = (
                    close > open_price
                    and close > _number(features, "prev_close5")
                    and _number(features, "vr5") >= float(params.get("vol_ratio_min", 1.25))
                )
            if not t2:
                return {
                    "action": "HOLD", "reason_code": "ENTRY_STAGE_2_NOT_CONFIRMED",
                    "evidence": {"t2": False},
                }

        else:
            stock_strong = (
                (_number(features, "stk_day_ret") > float(params.get("stock_strong_day_ret", 0.0))
                 and _number(features, "stk_ret3") > 0)
                or _number(features, "stk_hist15") > 0
            ) if params.get("require_stock_strong", True) else True
            above_ma = (
                _number(features, "c15_close") >= _number(features, "c15_ma20")
                if params.get("require_above_ma20", True) else True
            )
            t3 = bool(stock_strong and above_ma)
            if not t3:
                return {
                    "action": "HOLD", "reason_code": "ENTRY_STAGE_3_NOT_CONFIRMED",
                    "evidence": {"t3": False, "stock_strong": stock_strong, "above_ma20": above_ma},
                }

        # V1 checks the active tranche signal first, then the market gate.
        # Only the first tranche is constrained by the initial entry time window.
        index_available = _number(features, "idx_available") >= 1
        index_red = index_available and _text(features, "idx_regime15") == "red"
        gate_mode = params.get("gate_mode", "red")
        index_volume = None
        if gate_mode == "red":
            gate_ok = index_red
        elif gate_mode == "red_volume":
            index_volume = _number(features, "idx_vr15")
            gate_ok = index_red and index_volume >= float(params.get("gate_vol_ratio", 1.15))
        elif gate_mode == "relaxed":
            index_hist5 = _number(features, "idx_hist5")
            index_hist5_prev = _number(features, "idx_hist5_prev")
            gate_ok = index_red or (
                index_available and index_hist5 > 0 and index_hist5_prev <= 0
            )
        else:
            raise EvaluationInputError("unknown_market_gate_mode")
        if not gate_ok:
            return {
                "action": "HOLD", "reason_code": "MARKET_GATE_BLOCKED",
                "evidence": {"index_red": index_red, "index_volume_ratio": index_volume},
            }
        if stage == 0:
            if mod is None:
                mod = _number(features, "mod")
            time_ok = (
                _hhmm_minutes(int(params.get("no_buy_before", 945)))
                <= mod <= _hhmm_minutes(int(params.get("last_entry", 1430)))
            )
            if not time_ok:
                return {"action": "HOLD", "reason_code": "OUTSIDE_ENTRY_TIME", "phase": phase}
        ratio, label = tranches[stage]
        cumulative = sum(float(item[0]) for item in tranches[:stage + 1])
        return {
            "action": "BUY", "reason_code": f"ENTRY_STAGE_{stage + 1}_CONFIRMED",
            "filled_stage": stage, "next_filled_stage": stage + 1,
            "tranche_ratio": float(ratio), "target_position_pct": round(cumulative * 100, 6),
            "tranche_label": str(label), "fill_policy": "next_executable_bar_only",
            "evidence": {"phase": phase, "in_window": in_window, "time_ok": time_ok,
                         "t1": t1, "t2": t2, "t3": t3,
                         "market_gate": gate_mode, "index_red": index_red,
                         "index_volume_ratio": index_volume,
                         "stock_strong": stock_strong, "above_ma20": above_ma},
        }
    except (EvaluationInputError, TypeError, ValueError, OverflowError) as exc:
        return {"action": "BLOCKED", "reason_code": "ENTRY_INPUT_BLOCKED", "reason": str(exc)}


def evaluate_exit_state(
    contract: Mapping[str, Any],
    features: Mapping[str, Any],
    state: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate exits in the same priority order as the production V1 Session."""
    if not state.get("has_position"):
        return {"action": "HOLD", "reason_code": "NO_POSITION"}
    try:
        staged_policy = contract.get("macd_exit_policy")
        params = contract.get("parameters")
        # Isolated staged-policy contracts have no frozen sell parameter set;
        # they exercise the staged MACD evaluator only.
        if not isinstance(params, Mapping):
            if isinstance(staged_policy, Mapping):
                _quality(features)
                return _evaluate_staged_macd_exit(staged_policy, features, state)
            raise EvaluationInputError("exit_parameters_missing")

        # State-derived hard stop and take-profit checks must not depend on
        # discretionary indicator freshness or a synthetic feature __meta__.
        pnl_pct = _state_number(state, "unrealized_pnl_pct")
        stop_loss_pct = float(params.get("stop_loss_pct", 0.015))
        if isinstance(staged_policy, Mapping) and staged_policy.get("stop_loss_pct") is not None:
            stop_loss_pct = min(stop_loss_pct, float(staged_policy["stop_loss_pct"]) / 100.0)
        if pnl_pct <= -stop_loss_pct * 100.0:
            return {"action": "EXIT", "reason_code": "HARD_STOP", "exit_ratio": 1.0}

        take_profit_pct = float(params.get("take_profit_pct", 0.0)) * 100.0
        if take_profit_pct > 0 and pnl_pct >= take_profit_pct:
            return {"action": "EXIT", "reason_code": "TAKE_PROFIT", "exit_ratio": 1.0}

        _quality(features)
        mod = _number(features, "mod")
        if mod >= _hhmm_minutes(int(params.get("force_exit", 1455))):
            return {"action": "EXIT", "reason_code": "FORCE_EXIT_TIME", "exit_ratio": 1.0}

        # V1 applies its staged MACD sell policy after the three unconditional
        # exits above and before the ordinary rule/index/habit/max-hold exits.
        if isinstance(staged_policy, Mapping):
            return _evaluate_staged_macd_exit(staged_policy, features, state)

        j, j_prev = _number(features, "j15l"), _number(features, "j15l_prev")
        k, d = _number(features, "k15l"), _number(features, "d15l")
        k_prev, d_prev = _number(features, "k15l_prev"), _number(features, "d15l_prev")
        kdj_top = ((j >= float(params.get("j_top", 80.0)) and j < j_prev)
                   or (k >= float(params.get("k_top", 80.0)) and k < d and k_prev >= d_prev))
        hist = _number(features, "hist")
        hist_prev = _number(features, "hist_prev5")
        macd_green = hist < 0 if params.get("green_mode", "state") == "state" else hist < 0 and hist_prev >= 0
        prev_low_break = _number(features, "close") < _number(features, "prev_low5")
        if kdj_top and macd_green and (
            prev_low_break if params.get("require_break_prev_low", True) else True
        ):
            return {"action": "EXIT", "reason_code": "KDJ_TOP_MACD_GREEN_BREAK", "exit_ratio": 1.0,
                    "evidence": {"kdj_top_turn": kdj_top, "macd_green": macd_green,
                                 "prev_low_break": prev_low_break}}

        index_green = (_number(features, "idx_available") >= 1
                       and _text(features, "idx_regime15") == "green")
        index_policy = params.get("exit_on_index_green", "all")
        if index_green and index_policy == "all":
            return {"action": "EXIT", "reason_code": "INDEX_GREEN_EXIT", "exit_ratio": 1.0}
        if index_green and index_policy == "half":
            return {"action": "REDUCE", "reason_code": "INDEX_GREEN_REDUCE", "exit_ratio": 0.5}

        if contract.get("entry_style") == "intraday_habit":
            if (mod >= _hhmm_minutes(int(params.get("habit_late_exit", 1430)))
                    and _number(features, "pd_late_selloff_streak") >= 1):
                return {"action": "EXIT", "reason_code": "PRIOR_DAY_LATE_SELLOFF", "exit_ratio": 1.0}
            if (_hhmm_minutes(1030) <= mod <= _hhmm_minutes(1100)
                    and _number(features, "pd_morning_high") >= 1 and pnl_pct > 0):
                return {"action": "EXIT", "reason_code": "PRIOR_DAY_MORNING_HIGH", "exit_ratio": 1.0}

        hold_bars = state.get("hold_bars")
        if not isinstance(hold_bars, int) or isinstance(hold_bars, bool) or hold_bars < 0:
            raise EvaluationInputError("hold_bars_missing_or_invalid")
        if hold_bars >= int(params.get("max_hold_bars", 24)):
            return {"action": "EXIT", "reason_code": "MAX_HOLD_BARS", "exit_ratio": 1.0}
        return {"action": "HOLD", "reason_code": "EXIT_RULES_NOT_TRIGGERED"}
    except (EvaluationInputError, TypeError, ValueError, OverflowError) as exc:
        return {"action": "BLOCKED", "reason_code": "EXIT_INPUT_BLOCKED", "reason": str(exc)}


def _evaluate_staged_macd_exit(
    policy: Mapping[str, Any],
    features: Mapping[str, Any],
    state: Mapping[str, Any],
) -> dict[str, Any]:
    """V1 strategy_sell_policy-compatible staged 5m/30m MACD exit.

    The first 5m bearish state arms a partial exit. The remaining position waits
    for the configured 30m dead-cross/histogram-weakening confirmation. State
    transitions such as first_exit_done must be written only after confirmed fills.
    """
    fast = int(policy.get("macd_fast", 12))
    slow = int(policy.get("macd_slow", 26))
    signal = int(policy.get("macd_signal", 9))
    if (fast, slow, signal) != (12, 26, 9):
        raise EvaluationInputError("unsupported_v1_macd_parameters")
    mode = policy.get("first_exit_on_dead_cross", "half")
    ratio = float(policy.get("first_exit_ratio", 0.5))
    if mode not in {"half", "all"} or not 0 < ratio <= 1 or (mode == "all" and ratio != 1):
        raise EvaluationInputError("invalid_first_exit_policy")
    confirm = policy.get("remaining_exit_confirmation", "higher_tf_dead_cross")
    if confirm not in {"higher_tf_dead_cross", "higher_tf_hist_weakening", "either"}:
        raise EvaluationInputError("invalid_higher_timeframe_confirmation")
    protection = policy.get("profit_protection", "break_even_after_first_exit")
    if protection not in {"none", "break_even_after_first_exit", "trailing_after_first_exit"}:
        raise EvaluationInputError("invalid_profit_protection")
    current = dict(state)
    dif5, dea5 = _number(features, "dif5"), _number(features, "dea5")
    first_exit_armed = dif5 < dea5
    dead_cross30 = (
        _number(features, "prev_dif30") >= _number(features, "prev_dea30")
        and _number(features, "dif30") < _number(features, "dea30")
    )
    hist_weakening30 = (
        _number(features, "hist30") < _number(features, "prev_hist30")
        and _number(features, "hist30") < 0
    )
    if current.get("first_exit_done") is True:
        close = _number(features, "close")
        avg_entry = state.get("avg_entry_price")
        if protection == "break_even_after_first_exit":
            if not isinstance(avg_entry, (int, float)) or isinstance(avg_entry, bool) or float(avg_entry) <= 0:
                raise EvaluationInputError("average_entry_price_missing")
        if protection == "break_even_after_first_exit" and close <= float(avg_entry):
            return {"action": "EXIT", "reason_code": "MACD_BREAK_EVEN_PROTECTION",
                    "exit_ratio": 1.0, "state": current}
        if protection == "trailing_after_first_exit":
            peak = state.get("peak_after_first_exit")
            drawdown = float(policy.get("trailing_drawdown_pct", 1.0))
            if not isinstance(peak, (int, float)) or float(peak) <= 0 or not 0 < drawdown <= 5:
                raise EvaluationInputError("trailing_peak_or_drawdown_invalid")
            if close <= float(peak) * (1 - drawdown / 100):
                return {"action": "EXIT", "reason_code": "MACD_TRAILING_PROTECTION",
                        "exit_ratio": 1.0, "state": current}
        confirmed = {
            "higher_tf_dead_cross": dead_cross30,
            "higher_tf_hist_weakening": hist_weakening30,
            "either": dead_cross30 or hist_weakening30,
        }[confirm]
        if confirmed:
            return {"action": "EXIT", "reason_code": "MACD_30M_TREND_CONFIRMED",
                    "exit_ratio": 1.0, "state": current,
                    "evidence": {"dead_cross30": dead_cross30, "hist_weakening30": hist_weakening30}}
        return {"action": "HOLD", "reason_code": "WAIT_30M_TREND_CONFIRMATION",
                "state": current, "evidence": {"dead_cross30": dead_cross30,
                                                 "hist_weakening30": hist_weakening30}}
    if first_exit_armed:
        use_kdj = policy.get("use_kdj_confirmation", False)
        if not isinstance(use_kdj, bool):
            raise EvaluationInputError("use_kdj_confirmation_must_be_boolean")
        if use_kdj and _number(features, "j15l") < float(policy.get("kdj_overbought_j", 80.0)):
            return {"action": "HOLD", "reason_code": "MACD_FIRST_EXIT_KDJ_NOT_CONFIRMED",
                    "state": current}
        if mode == "all" or ratio >= 1:
            return {"action": "EXIT", "reason_code": "MACD_FIRST_EXIT_ALL",
                    "exit_ratio": 1.0, "state": current}
        return {"action": "REDUCE", "reason_code": "MACD_FIRST_EXIT_PARTIAL",
                "exit_ratio": ratio, "state": current,
                "note": "first_exit_done must be set only after the partial fill is confirmed"}
    return {"action": "HOLD", "reason_code": "MACD_FIRST_EXIT_NOT_ARMED", "state": current}
