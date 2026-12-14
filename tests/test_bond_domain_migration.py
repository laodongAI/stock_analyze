from __future__ import annotations

import ast
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_legacy_bond_rule_modules_are_canonical_domain_aliases():
    from stock_analysis import bond_risk as legacy_risk
    from stock_analysis import bond_trading_rules as legacy_rules
    from domains.bonds import risk, trading_rules

    assert legacy_risk is risk
    assert legacy_rules is trading_rules
    assert legacy_risk.analyze_bond_risk is risk.analyze_bond_risk
    assert legacy_rules.evaluate_order_rules is trading_rules.evaluate_order_rules


def test_bond_domain_rules_do_not_depend_on_infrastructure_or_transport():
    domain_root = PROJECT_ROOT / "backend" / "domains" / "bonds"
    forbidden_roots = (
        "stock_analysis",
        "infrastructure",
        "fastapi",
        "sqlite3",
        "redis",
        "requests",
        "akshare",
    )
    offenders = []
    for source in domain_root.glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                if any(module == root or module.startswith(root + ".") for root in forbidden_roots):
                    offenders.append(f"{source.name}:{node.lineno}:{module}")
    assert offenders == []
