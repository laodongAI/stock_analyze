# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest

from stock_analysis.strategy_domain import (
    SelectionStrategy,
    BuyStrategy,
    SellStrategy,
    RiskStrategy,
    StrategyCombination,
    StrategyKind,
    StrategyLifecycle,
    StrategyVersion,
    TradingStrategy,
    version_from_legacy_fusion,
)


def test_selection_and_trading_strategies_have_separate_contracts():
    selection = SelectionStrategy(
        strategy_id="select_oversold", name="超跌选债",
        factors={"macd_15m": "bull", "volume": "dry"},
        target_count=10,
    )
    trading = TradingStrategy(
        strategy_id="trade_swing", name="波段交易",
        timeframe="15m", entry={"macd": "bull"}, exit={"stop_loss": 0.02},
    )

    assert selection.target_count == 10
    assert selection.factors["macd_15m"] == "bull"
    assert trading.timeframe == "15m"
    assert trading.exit["stop_loss"] == 0.02
    assert not hasattr(selection, "entry")


def test_combination_requires_exact_positive_strategy_versions():
    combo = StrategyCombination(
        strategy_id="combo_a", name="组合A",
        selection_strategy_id="select_a", selection_version=2,
        trading_strategy_id="trade_b", trading_version=3,
    )
    assert combo.selection_version == 2
    assert combo.trading_version == 3

    with pytest.raises(ValueError, match="选股策略版本"):
        StrategyCombination(
            strategy_id="bad", name="bad",
            selection_strategy_id="select_a", selection_version=0,
            trading_strategy_id="trade_b", trading_version=1,
        )


def test_strategy_version_digest_is_stable_and_covers_snapshot():
    first = StrategyVersion(
        strategy_id="trade_a", version=1, kind=StrategyKind.TRADING,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition={"entry": {"macd": "bull"}, "risk": {"stop": 0.02}},
    )
    reordered = StrategyVersion(
        strategy_id="trade_a", version=1, kind=StrategyKind.TRADING,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition={"risk": {"stop": 0.02}, "entry": {"macd": "bull"}},
    )
    changed = StrategyVersion(
        strategy_id="trade_a", version=1, kind=StrategyKind.TRADING,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition={"entry": {"macd": "bull"}, "risk": {"stop": 0.03}},
    )

    assert first.digest == reordered.digest
    assert first.digest != changed.digest
    assert len(first.digest) == 64


def test_version_rejects_parent_not_older_than_current():
    with pytest.raises(ValueError, match="parent_version"):
        StrategyVersion(
            strategy_id="trade_a", version=2, kind=StrategyKind.TRADING,
            lifecycle=StrategyLifecycle.RESEARCH,
            definition={}, parent_version=2,
        )


def test_legacy_fusion_record_adapts_without_approving_it():
    version = version_from_legacy_fusion({
        "strategy_id": "bond_oversold_v1",
        "version": 4,
        "name": "超跌企稳",
        "config": {"min_score": 0.5},
        "execution": {"stop_loss": 0.02},
    })

    assert version.kind is StrategyKind.TRADING
    assert version.lifecycle is StrategyLifecycle.RESEARCH
    assert version.snapshot()["definition"]["legacy_source"] == "fusion_strategy_version"
    assert version.snapshot()["definition"]["execution"]["stop_loss"] == 0.02


def test_snapshot_rejects_non_json_values():
    version = StrategyVersion(
        strategy_id="bad", version=1, kind=StrategyKind.TRADING,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition={"runtime": object()},
    )
    with pytest.raises(TypeError, match="不支持的值类型"):
        _ = version.digest


def test_buy_sell_and_risk_have_independent_domain_contracts():
    buy = BuyStrategy(strategy_id="buy.open_strength", name="开盘强势买入",
                      timeframe="15m", entry={"open_15m_strength": True})
    sell = SellStrategy(strategy_id="sell.profit_guard", name="动态利润保护",
                        timeframe="5m+15m", exit={"macd_weak": True},
                        profit_protection={"trail_drawdown_pct": 1.0})
    risk = RiskStrategy(strategy_id="risk.conservative", name="保守风控",
                        max_trade_loss_pct=1.8, max_single_position_pct=12,
                        rules={"daily_loss_limit_pct": 3})
    assert buy.entry["open_15m_strength"] is True
    assert sell.exit["macd_weak"] is True
    assert sell.profit_protection["trail_drawdown_pct"] == 1.0
    assert risk.max_trade_loss_pct == 1.8
    assert risk.rules["daily_loss_limit_pct"] == 3
    with pytest.raises(ValueError, match="不超过2%"):
        RiskStrategy(strategy_id="risk.invalid", name="超限风控", max_trade_loss_pct=2.5)
