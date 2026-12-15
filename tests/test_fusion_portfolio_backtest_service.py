from dataclasses import dataclass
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


@dataclass(frozen=True)
class _Cost:
    commission: float = 0.0005
    min_commission: float = 5.0
    slippage: float = 0.001


def _service(captured=None, *, missing=None):
    definition = {
        "name": "Fusion demo", "version": 3, "config": {"rules": []},
        "execution": {
            "cash": 100000, "stop_loss": 0.02, "take_profit": 0.05,
            "max_hold_bars": 12, "intraday_only": True,
        },
    }
    catalog = SimpleNamespace(get=lambda strategy_id, version=None:
                              definition if strategy_id in ("fusion-001", "bond_oversold_v1") and version in (None, 3) else None)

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
        return {
            "metrics": {"total_return": 0.02}, "trades": [],
            "significance": {"benchmark_buy_hold": {"return": 0.01}},
            "account": {"max_exposure_seen": 0.8, "rejected_entries": 1},
        }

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
        run_market_regime=lambda *args, **kwargs: {"regimes": []},
        run_regime_matrix=lambda *args, **kwargs: {"matrix": []},
        run_walk_forward=lambda *args, **kwargs: {"windows": []},
        fetch_spot=lambda: "spot",
        rank_candidates=lambda spot, limit: {
            "candidates": [
                {"code": "123001", "name": "A", "score_parts": {"rebound": 8, "kdj_15m": 10}},
                {"code": "123002", "name": "B", "score_parts": {"rebound": 5, "kdj_15m": 6}},
            ],
            "as_of": "2026-11-16", "rule_version": "r1",
        },
        presets=[{"strategy_id": "bond_oversold_v1", "name": "超跌反弹"}],
        minute_params=SimpleNamespace(stop_loss=0.02, take_profit=0.0),
        bond_cost=_Cost(),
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


def test_fusion_cost_stress_keeps_same_signal_overrides_across_cost_multipliers():
    result = _service().cost_stress({
        "strategy_id": "fusion-001", "version": 3,
        "codes": ["123001", "123002"],
    })
    assert [item["cost_multiplier"] for item in result["scenarios"]] == [1.0, 1.5, 2.0]
    assert len(result["scenarios"]) == 3
    assert result["scenarios"][2]["commission"] == pytest.approx(0.00075)
    assert result["scenarios"][2]["slippage"] == pytest.approx(0.0015)


def test_fusion_market_regime_and_matrix_use_requested_index_and_saved_version():
    service = _service()
    regime = service.market_regimes({
        "strategy_id": "fusion-001", "version": 3,
        "codes": ["123001", "123002"], "index_code": "399006",
    })
    matrix = service.regime_matrix({
        "strategy_id": "fusion-001", "version": 3,
        "codes": ["123001", "123002"], "index_code": "000001",
        "n_splits": 3,
    })
    assert regime["index_code"] == "399006"
    assert regime["strategy_version"] == 3
    assert matrix["index_code"] == "000001"
    assert matrix["strategy_version"] == 3


def test_fusion_walk_forward_binds_frozen_version_and_window_parameters():
    result = _service().walk_forward({
        "strategy_id": "fusion-001", "version": 3,
        "codes": ["123001", "123002"], "n_splits": 5,
        "initial_history_ratio": 0.6,
    })
    assert result["strategy_id"] == "fusion-001"
    assert result["strategy_version"] == 3
    assert result["codes"] == ["123001", "123002"]


def test_fusion_research_compare_ranks_strategy_specific_top10_and_keeps_caveat():
    service = _service()
    service.portfolio = lambda body: {
        "metrics": {"total_return": 0.12, "max_drawdown": -0.03, "trades": 25},
        "data_ranges": {}, "skipped": [], "trades": [], "equity": {},
    }
    result = service.research_compare({"cash": 100000})
    assert result["candidate_count"] == 2
    assert result["runs"][0]["strategy_id"] == "bond_oversold_v1"
    assert result["runs"][0]["rank_eligible"] is True
    assert result["runs"][0]["selected_codes"] == ["123001", "123002"]
    assert "幸存者偏差" in result["caveat"]
