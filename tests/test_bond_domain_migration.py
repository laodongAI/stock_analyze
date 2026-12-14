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


def test_bond_lifecycle_rules_are_domain_owned_and_legacy_query_is_preserved():
    from stock_analysis import bond_lifecycle as legacy
    from application.queries import bond_lifecycle as canonical_query
    from domains.bonds import lifecycle

    assert legacy is canonical_query
    assert legacy.evaluate_bond_lifecycle is lifecycle.evaluate_bond_lifecycle
    assert callable(legacy.load_bond_lifecycle)


def test_bond_lifecycle_domain_has_no_database_or_provider_dependencies():
    source = PROJECT_ROOT / "backend" / "domains" / "bonds" / "lifecycle.py"
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    forbidden = ("stock_analysis", "infrastructure", "sqlite3", "fastapi", "requests")
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        else:
            continue
        offenders.extend(
            f"{source.name}:{node.lineno}:{module}"
            for module in modules
            if any(module == root or module.startswith(root + ".") for root in forbidden)
        )
    assert offenders == []



def test_legacy_sector_matching_facade_delegates_without_network_for_empty_input(monkeypatch):
    from stock_analysis import bonds
    from domains.bonds.sector_matching import match_sector

    monkeypatch.setattr(
        bonds, "_board_map",
        lambda: (_ for _ in ()).throw(AssertionError("empty industry must not fetch boards")),
    )
    assert bonds.match_sector("") is None
    assert bonds.match_sector("未知") is None

    monkeypatch.setattr(bonds, "_board_map", lambda: ["银行", "专用设备"])
    assert bonds.match_sector("货币金融服务") == match_sector(
        "货币金融服务", ["银行", "专用设备"],
    )
