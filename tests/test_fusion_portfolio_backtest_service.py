from types import SimpleNamespace
import logging

import pandas as pd
import pytest

from application.services.fusion_portfolio_backtest import (
    FusionPortfolioBacktestError, FusionPortfolioBacktestService,
)


def _bars():
    stamps = pd.date_range("2026-11-16 09:30", periods=65, freq="5min")
    close = pd.Series([100 + i * 0.1 for i in range(65)])
    return pd.DataFrame({
        "datetime": stamps, "open": close, "high": close + 0.2,
        "low": close - 0.2, "close": close, "volume": [1000] * 65,
    })


def _service(captured=None, *, missing=None):
    definition = {
        "name": "Fusion demo", "version": 3, "config": {"rules": []},
        "execution": {
            "cash": 100000, "stop_loss": 0.02, "take_profit": 0.05,
            "max_hold_bars": 12, "intraday_only": True,
        },
    }
    catalog = SimpleNamespace(get=lambda strategy_id, version=None:
                              definition if strategy_id == "fusion-001" and version in (None, 3) else None)

    def build_signals(frame, config, stock_bars=None):
        n = len(frame)
        return {
            "bars": frame, "entry": pd.Series([False] * n),
            "exit_sig": pd.Series([False] * n),
            "stock_linkage_available": stock_bars is not None,
            "stock_linkage_match_ratio": 1.0 if stock_bars is not None else 0.0,
            "stock_linkage_data_coverage": 1.0 if stock_bars is not None else 0.0,
            "stock_linkage_missing_bars": 0,
        }

    def run_portfolio(frames, params, *args, **kwargs):
        if captured is not None:
            captured["portfolio_codes"] = set(frames)
            captured["overrides"] = kwargs["signal_overrides"]
        return {"metrics": {"total_return": 0.02}, "trades": []}

    def run_ablation(frames, stock_frames, codes, config, **kwargs):
        if captured is not None:
            captured["ablation_codes"] = list(codes)
            captured["ablation_cash"] = kwargs["cash"]
        return {"variants": []}

    return FusionPortfolioBacktestService(
        catalog=catalog,
        fetch_bond_bars=lambda code, period: None if missing == code else _bars(),
        fetch_stock_bars=lambda code, period: _bars(),
        fetch_index_bars=lambda code, period: _bars(),
        bond_stock_mapping=lambda code: {"stock_code": "300001"},
        build_signals=build_signals, run_portfolio=run_portfolio,
        run_ablation=run_ablation,
        minute_params=SimpleNamespace(stop_loss=0.02, take_profit=0.0),
        logger=logging.getLogger("fusion-portfolio-test"),
    )


def test_fusion_portfolio_uses_exact_strategy_version_and_shared_cash():
    captured = {}
    result = _service(captured).portfolio({
        "strategy_id": "fusion-001", "version": 3,
        "codes": ["123001", "123002", "123001"],
        "cash": 120000, "max_positions": 4,
    })
    assert captured["portfolio_codes"] == {"123001", "123002"}
    assert set(captured["overrides"]) == {"123001", "123002"}
    assert result["strategy_version"] == 3
    assert result["strategy_id"] == "fusion-001"
    assert result["codes"] == ["123001", "123002"]


def test_fusion_ablation_reuses_shared_market_data_preparation():
    captured = {}
    result = _service(captured).ablation({
        "strategy_id": "fusion-001", "version": 3,
        "codes": ["123001", "123002"], "cash": 150000,
    })
    assert captured["ablation_codes"] == ["123001", "123002"]
    assert captured["ablation_cash"] == 150000
    assert result["strategy_version"] == 3


def test_fusion_portfolio_rejects_unknown_version_bad_codes_and_insufficient_data():
    with pytest.raises(FusionPortfolioBacktestError, match="未找到"):
        _service().portfolio({"strategy_id": "fusion-001", "version": 9, "codes": ["123001", "123002"]})
    with pytest.raises(FusionPortfolioBacktestError, match="6位数字"):
        _service().portfolio({"strategy_id": "fusion-001", "codes": ["bad", "123002"]})
    with pytest.raises(FusionPortfolioBacktestError, match="有效转债不足2只"):
        _service(missing="123001").portfolio({
            "strategy_id": "fusion-001", "codes": ["123001", "123002"],
        })
