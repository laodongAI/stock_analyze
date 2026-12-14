from __future__ import annotations

import pandas as pd
import pytest

from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.application.review_calculators import (
    LossReviewSettings, MissedBuySettings, MissedSellSettings,
)
from backend.strategy_v2.application.review_context_builder import (
    ReviewContextBuilder, ReviewContextUnavailable,
)


def _inputs():
    stamp = pd.Timestamp("2026-10-05T09:35:00+08:00").to_pydatetime()
    context = DecisionContext(
        run_id="run-1", snapshot_id="snapshot-1", symbol="123001", timeframe="5m",
        as_of=stamp, bar_timestamp=stamp, closed_bar=True,
        features={"__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "bar_timestamp": stamp.isoformat(), "as_of": stamp.isoformat(),
            "source_revision": "rev-1",
        }},
        execution_mode="backtest",
    )
    market = {
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
        "idx_regime15": "red", "j15l": 20.0, "j15l_prev": 19.0,
        "k15l": 30.0, "d15l": 25.0, "vr5": 1.2,
        "stk_ret3": 0.01, "stk_day_ret": 0.02, "stk_hist15": 0.01,
        "c15_breakout_high": 100.0, "c15_low_prev": 99.0,
        "phase": "POST", "f15_bars": 0, "hist": 0.2, "hist_prev5": 0.1,
        "prev_low5": 99.0, "node_mod": 575,
    }
    signals = {
        key: False for key in (
            "kdj_at_bottom", "t1", "time_ok", "gate_ok",
            "kdj_top_turn", "macd_green", "break_prev_low",
            "vol_ok", "momentum_up",
        )
    }
    key = ("123001", stamp.isoformat())
    return {
        "contexts": [context],
        "market_rows_by_bar": {key: market},
        "signals_by_bar": {key: signals},
        "requirement_notes_by_bar": {key: {"t1": ([], ["量能不足"]), "sell": ([], ["MACD未转绿"])}},
        "trades": [],
        "events": [],
        "loss_settings": LossReviewSettings(entry_style="kdj_node", vol_ratio_min=1.0),
        "missed_buy_settings": MissedBuySettings(
            last_entry_minute=14 * 60 + 30, order_valid_minutes=10,
            required_keys=("vol_ok", "momentum_up"),
        ),
        "missed_sell_settings": MissedSellSettings(),
        "strategy_version_refs": {
            kind: {"asset_id": f"{kind}-asset", "version": 1}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "signal_adapter_metadata": {
            "adapter_id": "v1-strategy-set-indicator-rules",
            "adapter_version": "1.0.0",
            "semantics": "v1_indicator_rule_signals",
            "future_data": False,
        },
        "symbol_names": {"123001": "测试转债"},
    }


def test_context_builder_requires_complete_pit_inputs_and_binds_run_snapshot():
    result = ReviewContextBuilder().build(**_inputs())
    assert result.run_id == "run-1"
    assert result.snapshot_id == "snapshot-1"
    assert result.source_bar_count == 1
    code = result.dataset["123001"]
    assert code.name == "测试转债"
    assert code.frame.iloc[0]["close"] == 100.5
    assert code.signals["t1"].tolist() == [False]
    assert code.requirement_notes["t1"][0] == ([], ["量能不足"])


def test_context_builder_fails_closed_on_missing_signal_or_version_scope():
    args = _inputs()
    key = next(iter(args["signals_by_bar"]))
    del args["signals_by_bar"][key]["t1"]
    with pytest.raises(ReviewContextUnavailable, match="signals"):
        ReviewContextBuilder().build(**args)


def test_context_builder_rejects_cross_run_trade_evidence():
    args = _inputs()
    args["trades"] = [{
        "run_id": "other-run", "snapshot_id": "snapshot-1", "code": "123001",
    }]
    with pytest.raises(ReviewContextUnavailable, match="交易记录"):
        ReviewContextBuilder().build(**args)


def test_review_calculation_service_runs_all_three_metrics_and_builds_report():
    from backend.strategy_v2.application.review_calculation_service import ReviewCalculationService

    context = ReviewContextBuilder().build(**_inputs())
    result = ReviewCalculationService().calculate(
        context, report_id="review-1", generated_at="2026-12-14T12:00:00+08:00",
    )
    report = result["report"]
    assert report.run_id == context.run_id
    assert report.snapshot_id == context.snapshot_id
    assert len(report.metric_definitions) == 3
    assert result["calculations"]["losses"]["trades"] == 0
    assert result["calculations"]["missed_buys"]["episodes"] == 0
    assert result["calculations"]["missed_sells"]["count"] == 0
