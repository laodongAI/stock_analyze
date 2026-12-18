"""Versioned, fail-closed convertible-bond pre-scoring hard filters.

The caller must provide point-in-time daily/terms evidence. Missing evidence is
never interpreted as a safe value. Thresholds are configuration, not globals
mutated at runtime.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


_RATING_ORDER = {
    "AAA": 8, "AA+": 7, "AA": 6, "AA-": 5,
    "A+": 4, "A": 3, "A-": 2, "BBB": 1,
}


@dataclass(frozen=True, slots=True)
class HardFilterConfig:
    config_version: str = "cb-hard-filters-v1"
    profile: str = "balanced"
    min_avg_amount_5d: float = 30_000_000.0
    min_remaining_size: float = 200_000_000.0
    max_redeem_days_remaining: int = 5
    min_price_premium_pair_price: float = 150.0
    min_price_premium_pair_pct: float = 35.0
    watch_price_floor: float = 130.0
    watch_premium_pct: float = 25.0
    minimum_credit_rating: str = "AA-"
    min_months_to_maturity: float = 3.0
    watch_months_to_maturity: float = 6.0


_REQUIRED = (
    "is_redeem_announced", "redeem_days_remaining", "avg_amount_5d",
    "remaining_size", "price", "premium_pct", "is_stock_st",
    "credit_rating", "delisting_risk", "is_suspended",
    "months_to_maturity", "failed_repricing_consecutive_limit_down",
)


def evaluate_hard_filters(
    candidate: Mapping[str, Any],
    config: HardFilterConfig | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return an auditable decision. Unknown mandatory fields block new entry."""
    if config is None:
        cfg = HardFilterConfig()
    elif isinstance(config, HardFilterConfig):
        cfg = config
    elif isinstance(config, Mapping):
        allowed = set(HardFilterConfig.__dataclass_fields__)
        unknown = set(config) - allowed
        if unknown:
            raise ValueError("unknown hard-filter config fields: " + ", ".join(sorted(unknown)))
        cfg = HardFilterConfig(**dict(config))
    else:
        raise TypeError("hard-filter config must be a mapping or HardFilterConfig")

    missing = [key for key in _REQUIRED if key not in candidate or candidate[key] is None]
    reasons: list[str] = []
    warnings: list[str] = []
    if missing:
        reasons.extend(f"EVIDENCE_MISSING:{key}" for key in missing)
        return {
            "config_version": cfg.config_version, "passed": False,
            "new_entry_allowed": False, "reasons": reasons,
            "warnings": warnings, "missing_evidence": missing,
        }

    def number(key: str) -> float | None:
        value = candidate.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    numeric_keys = (
        "redeem_days_remaining", "avg_amount_5d", "remaining_size",
        "price", "premium_pct", "months_to_maturity",
        "failed_repricing_consecutive_limit_down",
    )
    invalid = [key for key in numeric_keys if number(key) is None]
    if invalid:
        reasons.extend(f"EVIDENCE_INVALID:{key}" for key in invalid)
    rating = str(candidate.get("credit_rating") or "").strip().upper()
    if rating not in _RATING_ORDER:
        reasons.append("EVIDENCE_INVALID:credit_rating")

    if invalid or any(item.startswith("EVIDENCE_INVALID") for item in reasons):
        return {
            "config_version": cfg.config_version, "passed": False,
            "new_entry_allowed": False, "reasons": reasons,
            "warnings": warnings, "missing_evidence": [],
        }

    if candidate["is_redeem_announced"] is True:
        reasons.append("HARD_FILTER_REDEEM_ANNOUNCED")
    redeem_days = number("redeem_days_remaining")
    if redeem_days is not None and 0 <= redeem_days <= cfg.max_redeem_days_remaining:
        reasons.append("HARD_FILTER_REDEEM_IMMINENT")
    elif redeem_days is not None and redeem_days <= 10:
        warnings.append("REDEEM_COUNT_WARNING")
    if candidate["is_suspended"] is True:
        reasons.append("HARD_FILTER_SUSPENDED")
    if candidate["is_stock_st"] is True:
        reasons.append("HARD_FILTER_ST_STOCK")
    if candidate["delisting_risk"] is True:
        reasons.append("HARD_FILTER_DELISTING_RISK")
    if _RATING_ORDER[rating] < _RATING_ORDER[cfg.minimum_credit_rating]:
        reasons.append("HARD_FILTER_CREDIT_RATING")
    if number("avg_amount_5d") < cfg.min_avg_amount_5d:
        reasons.append("HARD_FILTER_LIQUIDITY")
    if number("remaining_size") < cfg.min_remaining_size:
        reasons.append("HARD_FILTER_REMAINING_SIZE")
    price, premium = number("price"), number("premium_pct")
    if price > cfg.min_price_premium_pair_price and premium > cfg.min_price_premium_pair_pct:
        reasons.append("HARD_FILTER_HIGH_PRICE_HIGH_PREMIUM")
    elif price >= cfg.watch_price_floor and premium > cfg.watch_premium_pct:
        warnings.append("PRICE_PREMIUM_WATCH_NO_NEW_ENTRY")
        reasons.append("HARD_FILTER_PRICE_PREMIUM_WATCH")
    months = number("months_to_maturity")
    if months < cfg.min_months_to_maturity:
        reasons.append("HARD_FILTER_NEAR_MATURITY")
    elif months < cfg.watch_months_to_maturity:
        warnings.append("MATURITY_WATCH")
    if number("failed_repricing_consecutive_limit_down") >= 2:
        reasons.append("HARD_FILTER_FAILED_REPRICING_LIMIT_DOWN")

    passed = not reasons
    return {
        "config_version": cfg.config_version, "passed": passed,
        "new_entry_allowed": passed, "reasons": reasons,
        "warnings": warnings, "missing_evidence": [],
    }
