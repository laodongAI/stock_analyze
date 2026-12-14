from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_market_indicator_modules_keep_legacy_module_identity():
    from stock_analysis import indicator_cache as legacy_cache
    from stock_analysis import indicators as legacy_indicators
    from domains.market import indicators as canonical_indicators
    from infrastructure.cache import indicator_cache as canonical_cache

    assert legacy_indicators is canonical_indicators
    assert legacy_cache is canonical_cache
    assert legacy_indicators.macd is canonical_indicators.macd
    assert legacy_cache.get_indicators is canonical_cache.get_indicators


def test_indicator_cache_uses_the_single_market_domain_indicator_implementation():
    from infrastructure.cache import indicator_cache
    from domains.market import indicators

    assert indicator_cache.macd is indicators.macd
    assert indicator_cache.kdj is indicators.kdj
    assert indicator_cache.rsi is indicators.rsi


def test_market_domain_and_cache_packages_are_real_source_packages():
    assert (PROJECT_ROOT / "backend" / "domains" / "market" / "indicators.py").is_file()
    assert (PROJECT_ROOT / "backend" / "infrastructure" / "cache" / "indicator_cache.py").is_file()
