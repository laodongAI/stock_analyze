"""Pure scoring policy for immutable convertible-bond selection strategies."""
from __future__ import annotations

from typing import Any, Mapping


def weighted_score(
    item: Mapping[str, Any],
    weights: Mapping[str, Any],
    enabled_rules: Mapping[str, Any] | None = None,
) -> float:
    """Apply factor switches, normalized weights and the canonical default mix."""
    parts = dict(item.get("score_parts") or {})
    enabled = dict(enabled_rules or {})
    if enabled.get("opening_15m_strength") is False:
        parts["opening_15m_strength"] = 0
    if enabled.get("prior_2day_price_volume") is False:
        parts["prior_2day_price_volume"] = 0
    if enabled.get("macd_acceleration") is False:
        parts["macd_acceleration_15m"] = 0
        parts["macd_5m"] = 0
    if enabled.get("kdj_bottom_turn") is False:
        parts["kdj_15m"] = 0
    if enabled.get("higher_high_higher_low") is False:
        parts["higher_high_higher_low"] = 0
    if enabled.get("second_bottom_confirmation") is False:
        parts["second_bottom_15m"] = 0
    if enabled.get("stock_bond_relative_strength") is False:
        parts["stock_strength"] = 0
        parts["stock_linkage_15m"] = 0
    factor_values = {
        "amount": float(parts.get("liquidity", 0) or 0) / 15.0,
        "relative_strength": (
            float(parts.get("stock_strength", 0) or 0) / 12.0
            + float(parts.get("stock_linkage_15m", 0) or 0) / 5.0
            + float(parts.get("opening_15m_strength", 0) or 0) / 10.0
        ) / 3.0,
        "support": (
            float(parts.get("kdj_15m", 0) or 0) / 12.0
            + float(parts.get("second_bottom_15m", 0) or 0) / 10.0
        ) / 2.0,
        "momentum": (
            float(parts.get("bond_momentum", 0) or 0) / 8.0
            + float(parts.get("rebound", 0) or 0) / 10.0
            + float(parts.get("macd_acceleration_15m", 0) or 0) / 10.0
            + float(parts.get("macd_5m", 0) or 0) / 6.0
        ) / 4.0,
        "volume": float(parts.get("volume", 0) or 0) / 10.0,
        "prior_2day": float(parts.get("prior_2day_price_volume", 0) or 0) / 10.0,
        "structure": float(parts.get("higher_high_higher_low", 0) or 0) / 10.0,
    }
    normalized = {}
    for key, value in factor_values.items():
        try:
            normalized[key] = max(
                0.0, min(1.0, float(weights.get(key, 0) or 0))
            )
        except (TypeError, ValueError):
            normalized[key] = 0.0
    total_weight = sum(normalized.values())
    if total_weight <= 0:
        normalized = {
            "amount": .2, "relative_strength": .2, "support": .15,
            "momentum": .15, "volume": .1, "prior_2day": .1,
            "structure": .1,
        }
        total_weight = 1.0
    return round(
        sum(
            factor_values[key] * normalized[key]
            for key in factor_values
        ) / total_weight * 100,
        4,
    )


__all__ = ["weighted_score"]
