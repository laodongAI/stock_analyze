from __future__ import annotations

import ast
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_legacy_strategy_domain_models_are_canonical_domain_aliases():
    from stock_analysis import strategy_domain as legacy
    from domains.strategy import legacy_models

    assert legacy is legacy_models
    assert legacy.StrategyKind is legacy_models.StrategyKind
    assert legacy.StrategyDefinition is legacy_models.StrategyDefinition
    assert legacy.StrategyVersion is legacy_models.StrategyVersion


def test_legacy_strategy_domain_models_do_not_depend_on_infrastructure():
    domain_root = PROJECT_ROOT / "backend" / "domains" / "strategy"
    forbidden = ("stock_analysis", "infrastructure", "fastapi", "sqlite3", "redis", "requests")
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
            offenders.extend(
                f"{source.name}:{node.lineno}:{module}"
                for module in modules
                if any(module == root or module.startswith(root + ".") for root in forbidden)
            )
    assert offenders == []


def test_sell_policy_is_domain_owned_and_reuses_canonical_market_macd():
    from stock_analysis import strategy_sell_policy as legacy
    from domains.strategy import sell_policy
    from domains.market.indicators import macd

    assert legacy is sell_policy
    assert legacy.MacdSellPolicy is sell_policy.MacdSellPolicy
    values = [float(index) for index in range(1, 80)]
    dif, dea, hist = sell_policy._macd(values)
    expected = macd(
        __import__("pandas").Series(values, dtype="float64"),
        fast_min_periods=12,
        slow_min_periods=26,
        signal_min_periods=9,
    )
    assert dif.equals(expected["dif"])
    assert dea.equals(expected["dea"])
    assert hist.equals(expected["hist"])


def test_strategy_sell_policy_domain_does_not_duplicate_macd_formula():
    source = PROJECT_ROOT / "backend" / "domains" / "strategy" / "sell_policy.py"
    text = source.read_text(encoding="utf-8")
    assert "ewm(span=12" not in text
    assert "calculate_macd" in text


def test_intraday_rules_are_domain_owned_and_legacy_import_is_preserved():
    from stock_analysis import paper_intraday_rules as legacy
    from domains.strategy import intraday_rules

    assert legacy is intraday_rules
    assert legacy.evaluate_intraday is intraday_rules.evaluate_intraday
