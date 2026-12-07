# -*- coding: utf-8 -*-
"""Server-side preflight checks for a typed strategy combination."""
from __future__ import annotations

import uuid
from typing import Any

from . import strategy_repository
from .strategy_domain import StrategyKind


EXPECTED = {
    "selection": StrategyKind.SELECTION.value,
    "buy": StrategyKind.BUY.value,
    "sell": StrategyKind.SELL.value,
    "risk": StrategyKind.RISK.value,
}


def run_risk_review(combination_id: str, version: int, actor: str = "operator") -> dict[str, Any]:
    combo = strategy_repository.get_version(combination_id, version)
    if not combo or combo.get("kind") != StrategyKind.COMBINATION.value:
        raise ValueError("策略组合版本不存在")
    definition = combo["snapshot"].get("definition") or {}
    refs = definition.get("refs") or {}
    checks: list[dict[str, Any]] = []
    for part, expected_kind in EXPECTED.items():
        ref = refs.get(part) or {}
        strategy_id, strategy_version = ref.get("strategy_id"), ref.get("version")
        item = None
        if strategy_id and strategy_version:
            item = strategy_repository.get_version(str(strategy_id), int(strategy_version))
        passed = bool(item and item.get("kind") == expected_kind and item.get("lifecycle") != "disabled")
        checks.append({
            "check": f"reference_{part}", "passed": passed,
            "detail": f"{strategy_id}@{strategy_version}" if item else "引用不存在、类型错误或已停用",
        })
    account = definition.get("account") or {}
    limits = {
        "initial_cash": (1000, 100_000_000),
        "max_single_position_pct": (0.01, 100),
        "max_total_exposure_pct": (0.01, 100),
        "max_trade_loss_pct": (0.01, 2),
        "max_drawdown_pct": (0.01, 30),
    }
    for field, (low, high) in limits.items():
        try:
            value = float(account[field])
            passed = low <= value <= high
        except (KeyError, TypeError, ValueError):
            value, passed = None, False
        checks.append({"check": field, "passed": passed, "value": value, "range": [low, high]})
    passed = all(check["passed"] for check in checks)
    report_id = "risk_" + uuid.uuid4().hex
    report = {
        "report_id": report_id, "strategy_id": combination_id, "version": int(version),
        "passed": passed, "checks": checks, "actor": actor,
        "source": "server_combination_risk_review",
    }
    evidence = None
    if passed:
        evidence = strategy_repository.register_validation_evidence(
            report_id, combination_id, int(version), "risk_review",
            "strategy_risk_review", report_id, report,
        )
    return {"report": report, "evidence": evidence}
