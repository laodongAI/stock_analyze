"""Deterministic synthetic fills and fixed-window CB5M shadow evaluation.

Pure calculation only: no broker, order, paper account, or execution engine imports.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from statistics import fmean
from typing import Any, Mapping, Sequence


@dataclass(frozen=True, slots=True)
class SyntheticExecution:
    side: str
    reference_price: float
    synthetic_price: float
    spread_bps: float
    slippage_bps: float
    fee_bps: float
    all_in_cost_bps: float
    executable: bool
    reason_code: str


@dataclass(frozen=True, slots=True)
class CB5MWindowEvaluation:
    signal_id: str
    observation_bars: int
    mfe_15m_pct: float | None
    mae_15m_pct: float | None
    mfe_30m_pct: float | None
    mae_30m_pct: float | None
    ret_15m_pct: float | None
    ret_30m_pct: float | None
    false_breakout_type: str
    completed: bool


def _positive(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}_must_be_numeric")
    result = float(value)
    if not isfinite(result) or result <= 0:
        raise ValueError(f"{name}_must_be_positive_finite")
    return result


def simulate_synthetic_execution(
    *, side: str, best_bid: float | None, best_ask: float | None,
    reference_price: float, extra_slippage_bps: float,
    fee_bps_per_side: float, available_notional: float | None = None,
    minimum_notional: float = 10000.0,
) -> SyntheticExecution:
    """Use executable side of quote plus conservative impact and fees.

    The returned object is evidence only. It never sends or reserves an order.
    """
    if side not in {"BUY", "SELL"}:
        raise ValueError("side_must_be_BUY_or_SELL")
    ref = _positive(reference_price, "reference_price")
    if not isfinite(extra_slippage_bps) or extra_slippage_bps < 0:
        raise ValueError("extra_slippage_bps_invalid")
    if not isfinite(fee_bps_per_side) or fee_bps_per_side < 0:
        raise ValueError("fee_bps_per_side_invalid")
    if best_bid is None or best_ask is None:
        return SyntheticExecution(side, ref, ref, 0.0, extra_slippage_bps,
                                  fee_bps_per_side, extra_slippage_bps + fee_bps_per_side,
                                  False, "QUOTE_MISSING")
    bid, ask = _positive(best_bid, "best_bid"), _positive(best_ask, "best_ask")
    if ask < bid:
        return SyntheticExecution(side, ref, ref, 0.0, extra_slippage_bps,
                                  fee_bps_per_side, extra_slippage_bps + fee_bps_per_side,
                                  False, "CROSSED_QUOTE")
    if available_notional is None or available_notional < minimum_notional:
        return SyntheticExecution(side, ref, ref, (ask / bid - 1) * 10000,
                                  extra_slippage_bps, fee_bps_per_side,
                                  extra_slippage_bps + fee_bps_per_side,
                                  False, "INSUFFICIENT_QUOTE_LIQUIDITY")
    spread_bps = (ask / bid - 1.0) * 10000.0
    touch = ask if side == "BUY" else bid
    impact_factor = 1.0 + extra_slippage_bps / 10000.0
    synthetic = touch * impact_factor if side == "BUY" else touch / impact_factor
    total_cost = spread_bps + extra_slippage_bps + fee_bps_per_side
    return SyntheticExecution(side, ref, synthetic, spread_bps, extra_slippage_bps,
                              fee_bps_per_side, total_cost, True, "SYNTHETIC_FILL_ONLY")


def evaluate_trigger_window(
    *, signal_id: str, entry_price: float, breakout_bar_low: float,
    bars_after_trigger: Sequence[Mapping[str, Any]],
    required_bars: int = 6, minimum_mfe_pct: float = 1.0,
    volume_contraction_ratio: float = 0.65,
    price_stall_max_pct: float = 0.15,
    underlying_weak_max_pct: float = 0.0,
) -> CB5MWindowEvaluation:
    """Evaluate a fixed 3-bar (15m) or 6-bar (30m) window."""
    entry = _positive(entry_price, "entry_price")
    brk_low = _positive(breakout_bar_low, "breakout_bar_low")
    if required_bars not in {3, 6}:
        raise ValueError("required_bars_must_be_3_or_6")
    bars = list(bars_after_trigger[:required_bars])
    if len(bars) < required_bars or any(row.get("completed") is not True for row in bars):
        return CB5MWindowEvaluation(signal_id, len(bars), None, None, None, None,
                                    None, None, "PENDING", False)

    highs = [_positive(row.get("high"), "bar_high") for row in bars]
    lows = [_positive(row.get("low"), "bar_low") for row in bars]
    closes = [_positive(row.get("close"), "bar_close") for row in bars]
    volumes = [_positive(row.get("volume"), "bar_volume") for row in bars]
    mfe_15 = (max(highs[:3]) / entry - 1.0) * 100.0
    mae_15 = (min(lows[:3]) / entry - 1.0) * 100.0
    mfe_30 = (max(highs) / entry - 1.0) * 100.0 if required_bars == 6 else None
    mae_30 = (min(lows) / entry - 1.0) * 100.0 if required_bars == 6 else None
    ret_15 = (closes[2] / entry - 1.0) * 100.0
    ret_30 = (closes[-1] / entry - 1.0) * 100.0 if required_bars == 6 else None

    struct = min(lows) < brk_low
    first_two_avg = fmean(volumes[:2])
    last_two_avg = fmean(volumes[-2:])
    price_stalled = abs((closes[-1] / closes[-3] - 1.0) * 100.0) < price_stall_max_pct
    stock_weak = any(
        row.get("underlying_change_pct") is not None
        and float(row["underlying_change_pct"]) <= underlying_weak_max_pct
        for row in bars[-2:]
    )
    no_follow = (
        last_two_avg <= first_two_avg * volume_contraction_ratio
        and price_stalled and stock_weak
    )
    fade = (
        required_bars == 6 and mfe_30 is not None and mfe_30 > 0
        and mfe_30 < minimum_mfe_pct and ret_30 is not None and ret_30 < 0
    )
    false_type = (
        "STRUCT" if struct else "NO_FOLLOW" if no_follow
        else "FADE" if fade else "NONE"
    )
    return CB5MWindowEvaluation(
        signal_id, len(bars), mfe_15, mae_15, mfe_30, mae_30,
        ret_15, ret_30, false_type, True,
    )


__all__ = [
    "SyntheticExecution", "CB5MWindowEvaluation",
    "simulate_synthetic_execution", "evaluate_trigger_window",
]
