"""Fail-closed evaluation of native V2 risk-policy contracts."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class RiskDecision:
    approved_for_entry: bool
    force_exit: bool
    allow_risk_reduction: bool
    blockers: tuple[dict[str, Any], ...]
    evidence: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "approved_for_entry": self.approved_for_entry,
            "force_exit": self.force_exit,
            "allow_risk_reduction": self.allow_risk_reduction,
            "blockers": list(self.blockers),
            "evidence": dict(self.evidence),
        }


def evaluate_risk_policy(
    contract: Mapping[str, Any],
    state: Mapping[str, Any],
    *,
    has_position: bool,
) -> RiskDecision:
    limits = contract.get("limits")
    if not isinstance(limits, Mapping):
        return RiskDecision(False, False, True, (
            {"field": "limits", "reason": "missing_or_invalid_contract"},
        ), {})
    checks = (
        ("estimated_loss_pct", "max_trade_loss_pct"),
        ("single_bond_position_pct", "max_single_position_pct"),
        ("total_position_pct", "max_total_exposure_pct"),
        ("participation_rate", "max_participation"),
    )
    blockers: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {}
    force_exit = has_position and state.get("stop_triggered") is True
    for observed_key, limit_key in checks:
        limit = limits.get(limit_key)
        if limit is None:
            continue
        observed = state.get(observed_key)
        valid = (
            isinstance(observed, (int, float)) and not isinstance(observed, bool)
            and math.isfinite(float(observed))
            and isinstance(limit, (int, float)) and not isinstance(limit, bool)
            and math.isfinite(float(limit))
        )
        if not valid:
            blockers.append({"field": observed_key, "limit": limit, "reason": "missing_or_invalid"})
            continue
        breached = (
            float(observed) >= float(limit)
            if observed_key == "estimated_loss_pct" else float(observed) > float(limit)
        )
        evidence[observed_key] = {"observed": float(observed), "limit": float(limit), "breached": breached}
        if breached:
            blockers.append({"field": observed_key, "observed": float(observed),
                             "limit": float(limit), "reason": "limit_exceeded"})
            if observed_key == "estimated_loss_pct" and has_position:
                force_exit = True
    daily_limit = limits.get("max_daily_loss_pct")
    if daily_limit is not None:
        observed_daily = state.get("daily_loss_pct")
        if (not isinstance(observed_daily, (int, float)) or isinstance(observed_daily, bool)
                or not math.isfinite(float(observed_daily))):
            blockers.append({"field": "daily_loss_pct", "limit": daily_limit, "reason": "missing_or_invalid"})
        elif float(observed_daily) >= float(daily_limit):
            blockers.append({"field": "daily_loss_pct", "observed": float(observed_daily),
                             "limit": float(daily_limit), "reason": "limit_exceeded"})
    if state.get("available_cash") is not None:
        cash = state.get("available_cash")
        if (not isinstance(cash, (int, float)) or isinstance(cash, bool)
                or not math.isfinite(float(cash)) or float(cash) <= 0):
            blockers.append({"field": "available_cash", "observed": cash, "reason": "insufficient_cash"})
    if force_exit and has_position:
        return RiskDecision(False, True, True, tuple(blockers), evidence)
    return RiskDecision(not blockers, False, True, tuple(blockers), evidence)
