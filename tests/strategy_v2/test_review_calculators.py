from __future__ import annotations

import numpy as np
import pandas as pd

from backend.strategy_v2.application.review_calculators import (
    LossReviewSettings,
    ReviewCodeData,
    classify_losses as classify_losses_v2,
)
from rs_helpers import make_code_data
from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_review as classify_losses_v1


def _trade(code, entry_at, exit_at, pnl, ret=0.0, **extra):
    return {
        "trade_id": f"t-{code}-{entry_at}", "code": code,
        "entry_at": entry_at, "exit_at": exit_at,
        "entry_price": 100.0, "exit_price": 100.0 + pnl / 100,
        "quantity": 100, "pnl": pnl, "ret": ret,
        "entry_fee": 0.5, "exit_fee": 0.5, "bars_held": 2,
        "exit_reason": "", "stages": [], **extra,
    }


def test_v2_loss_calculator_matches_v1_for_same_market_frames_and_trades():
    legacy_data = make_code_data(("110001", "110002", "110003"), days=10)
    frame = legacy_data["110001"].frame
    green = int(np.flatnonzero((frame["idx_regime15"] == "green").to_numpy())[0])
    stamp = lambda i: pd.Timestamp(frame.at[i, "dt"]).strftime("%Y-%m-%d %H:%M:%S")
    trades = [
        _trade("110001", stamp(green - 2), stamp(green + 3), -120.0, -0.012),
        _trade("110001", "2026-10-05 10:00:00", "2026-10-05 10:30:00", -40.0, -0.004, max_gain=0.02),
        _trade("999999", "2026-10-05 10:00:00", "2026-10-05 10:30:00", -10.0, -0.001),
        _trade("110002", "2026-10-05 10:00:00", "2026-10-05 10:30:00", 25.0, 0.002),
    ]
    strategy_set = presets.preset("rs_node_kdj")
    v1 = classify_losses_v1.classify_losses(legacy_data, strategy_set, trades)
    v2_data = {
        code: ReviewCodeData(
            code=code, name=item.name, frame=item.frame,
            signals=item.signals(strategy_set.rules),
        )
        for code, item in legacy_data.items()
    }
    v2 = classify_losses_v2(
        v2_data,
        LossReviewSettings(
            entry_style=strategy_set.rules.entry_style,
            vol_ratio_min=strategy_set.rules.vol_ratio_min,
        ),
        trades,
    )
    assert v2 == v1


def test_v2_loss_calculator_preserves_multi_cause_and_primary_order():
    rows = pd.DataFrame({
        "dt": pd.to_datetime([
            "2026-10-05 09:35:00", "2026-10-05 09:40:00", "2026-10-05 09:45:00",
        ]),
        "idx_regime15": ["green", "green", "green"],
        "low": [99.0, 98.0, 97.0],
        "j15l": [30.0, 25.0, 20.0],
        "vr5": [0.5, 0.6, 0.7],
        "stk_ret3": [-0.01, -0.01, -0.01],
        "stk_day_ret": [-0.02, -0.02, -0.02],
        "stk_hist15": [-0.01, -0.01, -0.01],
        "c15_breakout_high": [100.0, 100.0, 100.0],
        "c15_low_prev": [98.0, 98.0, 98.0],
        "phase": ["POST", "POST", "POST"],
        "f15_bars": [0, 0, 0],
    })
    data = {
        "123001": ReviewCodeData(
            code="123001", name="测试转债", frame=rows,
            signals={"kdj_at_bottom": np.array([False, False, False])},
        )
    }
    trade = _trade(
        "123001", "2026-10-05 09:40:00", "2026-10-05 09:50:00",
        -100.0, -0.01, exit_kind="force_exit",
    )
    result = classify_losses_v2(
        data, LossReviewSettings(entry_style="kdj_node", vol_ratio_min=1.0), [trade]
    )
    finding = result["items"][0]
    assert finding["causes"][:2] == ["index_green", "force_exit"]
    assert finding["causes"].count("no_volume") == 1
    assert result["causes"][0]["primary"] == 1
    assert result["trades"] == 1 and result["pnl"] == -100.0
