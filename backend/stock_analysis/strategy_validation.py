# -*- coding: utf-8 -*-
"""Server-side preflight checks for a typed strategy combination."""
from __future__ import annotations

import uuid
from typing import Any

from . import strategy_repository
from .strategy_domain import StrategyKind


def _in_range(value: Any, low: float, high: float) -> bool:
    try:
        number = float(value)
        return low <= number <= high
    except (TypeError, ValueError):
        return False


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
    resolved: dict[str, dict[str, Any]] = {}
    for part, expected_kind in EXPECTED.items():
        ref = refs.get(part) or {}
        strategy_id, strategy_version = ref.get("strategy_id"), ref.get("version")
        item = None
        if strategy_id and strategy_version:
            item = strategy_repository.get_version(str(strategy_id), int(strategy_version))
        passed = bool(item and item.get("kind") == expected_kind and item.get("lifecycle") != "disabled")
        if item and passed:
            resolved[part] = item
        checks.append({
            "check": f"reference_{part}", "passed": passed,
            "detail": f"{strategy_id}@{strategy_version}" if item else "引用不存在、类型错误或已停用",
        })
    for part, rule_field in (("buy", "entry_rules"), ("sell", "exit_rules"), ("risk", "risk_rules")):
        part_definition = (resolved.get(part, {}).get("snapshot", {}).get("definition") or {})
        rules = part_definition.get(rule_field) or {}
        checks.append({
            "check": f"{part}_{rule_field}_present",
            "passed": isinstance(rules, dict) and bool(rules),
            "detail": f"{rule_field}必须包含可执行规则",
        })
    selection_definition = (resolved.get("selection", {}).get("snapshot", {}).get("definition") or {})
    target_count = selection_definition.get("target_count")
    checks.append({
        "check": "selection_monitor_count_10",
        "passed": target_count == 10,
        "value": target_count,
        "expected": 10,
    })
    risk_definition = (resolved.get("risk", {}).get("snapshot", {}).get("definition") or {})
    risk_rules = risk_definition.get("risk_rules") or {}
    if risk_rules:
        max_trade_risk = risk_rules.get("max_trade_risk_ratio")
        checks.append({
            "check": "risk_asset_max_trade_risk",
            "passed": _in_range(max_trade_risk, 0.000001, 0.02),
            "value": max_trade_risk,
            "max": 0.02,
        })
        risk_account = risk_definition.get("account") or {}
        account = definition.get("account") or {}
        try:
            risk_single_pct = float(risk_account["max_single_position_ratio"]) * 100.0
            risk_total_pct = float(risk_account["max_total_exposure"]) * 100.0
            risk_trade_pct = float(max_trade_risk) * 100.0
            checks.extend([
                {"check": "risk_asset_single_position_within_combo",
                 "passed": 0 < risk_single_pct <= float(account["max_single_position_pct"]),
                 "value": risk_single_pct, "max": account.get("max_single_position_pct")},
                {"check": "risk_asset_total_exposure_within_combo",
                 "passed": 0 < risk_total_pct <= float(account["max_total_exposure_pct"]),
                 "value": risk_total_pct, "max": account.get("max_total_exposure_pct")},
                {"check": "risk_asset_trade_loss_within_combo",
                 "passed": 0 < risk_trade_pct <= float(account["max_trade_loss_pct"]),
                 "value": risk_trade_pct, "max": account.get("max_trade_loss_pct")},
            ])
        except (KeyError, TypeError, ValueError):
            checks.append({"check": "risk_asset_account_limits_present", "passed": False,
                           "detail": "风控资产缺少有效的单债、总仓位或单笔风险参数"})
    sell_definition = (resolved.get("sell", {}).get("snapshot", {}).get("definition") or {})
    exit_rules = sell_definition.get("exit_rules") or {}
    stop_loss_pct = exit_rules.get("stop_loss_pct")
    if stop_loss_pct is not None:
        checks.append({
            "check": "sell_stop_loss_limit",
            "passed": _in_range(stop_loss_pct, 0.000001, 0.02),
            "value": stop_loss_pct,
            "max": 0.02,
        })
        configured_risk = (risk_definition.get("risk_rules") or {}).get("max_trade_risk_ratio")
        if configured_risk is not None:
            try:
                risk_limit = float(configured_risk)
            except (TypeError, ValueError):
                risk_limit = 0.0
            checks.append({
                "check": "sell_stop_loss_within_risk_asset",
                "passed": _in_range(stop_loss_pct, 0.000001, risk_limit),
                "value": stop_loss_pct, "max": configured_risk,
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
