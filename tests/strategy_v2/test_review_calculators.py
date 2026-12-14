from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.strategy_v2.application.review_calculators import (
    LossReviewSettings,
    ReviewCodeData,
    classify_losses as classify_losses_v2,
)
from rs_helpers import make_code_data
from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_engine as engine_v1
from stock_analysis import strategy_set_review as classify_losses_v1



@pytest.fixture(scope="module")
def review_world():
    """Independent V1 oracle fixture; pytest fixtures are module-scoped unless shared via conftest."""
    legacy_data = make_code_data(("110001", "110002", "110003"), days=10)
    events = []

    def sink(kind, record):
        if kind == "event":
            events.append(record)

    replay = engine_v1.replay(
        legacy_data, [presets.preset("rs_node_kdj")], sink=sink,
    )
    result = replay["sets"][0]
    return legacy_data, result, [
        event for event in events if event.get("strategy_id") == "rs_node_kdj"
    ]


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


from backend.strategy_v2.application.review_calculators import (
    MissedBuySettings,
    MissedSellSettings,
    detect_missed_buys as detect_missed_buys_v2,
    detect_missed_sells as detect_missed_sells_v2,
)
from stock_analysis import strategy_set_review as review_v1
from stock_analysis import strategy_set_rules as rules_v1


def _v2_dataset_and_settings(legacy_data, strategy_set):
    output = {}
    for code, item in legacy_data.items():
        signals = item.signals(strategy_set.rules)
        notes = {}
        for stage in ("t1", "sell"):
            stage_notes = {}
            for index in range(len(item.frame)):
                stage_notes[index] = rules_v1.requirement_notes(
                    strategy_set.rules, stage, signals, index, item.frame
                )
            notes[stage] = stage_notes
        output[code] = ReviewCodeData(
            code=code, name=item.name, frame=item.frame, signals=signals,
            requirement_notes=notes,
        )
    buy_settings = MissedBuySettings(
        last_entry_minute=rules_v1._hhmm_to_minutes(strategy_set.rules.last_entry),
        order_valid_minutes=int(strategy_set.account.order_valid_minutes),
        required_keys=rules_v1._required_keys(strategy_set.rules, "t1"),
        condition_labels=rules_v1._LABELS,
    )
    sell_settings = MissedSellSettings(
        require_break_prev_low=strategy_set.rules.require_break_prev_low,
        condition_labels=rules_v1._LABELS,
    )
    return output, buy_settings, sell_settings


def test_v2_missed_buys_matches_v1_for_same_frames_events_and_trades(review_world):
    legacy_data, replay_result, events = review_world
    strategy_set = presets.preset("rs_node_kdj")
    v2_data, buy_settings, _sell_settings = _v2_dataset_and_settings(legacy_data, strategy_set)
    v1 = review_v1.detect_missed_buys(legacy_data, strategy_set, replay_result["trades"], events)
    v2 = detect_missed_buys_v2(v2_data, buy_settings, replay_result["trades"], events)
    assert v2 == v1


def test_v2_missed_sells_matches_v1_near_peak_and_tp_estimate(review_world):
    legacy_data, _replay_result, _events = review_world
    strategy_set = presets.preset("rs_node_kdj")
    frame = legacy_data["110001"].frame
    days = sorted(frame["day"].unique())
    rows = np.flatnonzero((frame["day"] == days[3]).to_numpy())
    window, next_row = rows[5:25], int(rows[25])
    closes = frame["close"].to_numpy(dtype=float)
    peak = int(window[np.argmax(closes[window])])
    entry_price = closes[peak] / 1.012
    stamp = lambda index: pd.Timestamp(frame.at[index, "dt"]).strftime("%Y-%m-%d %H:%M:%S")
    trade = _trade(
        "110001", stamp(int(window[0])), stamp(next_row), 0.0, 0.0,
        max_gain=closes[peak] / entry_price - 1,
    )
    trade["entry_price"], trade["quantity"] = entry_price, 1000
    v2_data, _buy_settings, sell_settings = _v2_dataset_and_settings(legacy_data, strategy_set)
    v1 = review_v1.detect_missed_sells(legacy_data, strategy_set, [trade])
    v2 = detect_missed_sells_v2(v2_data, sell_settings, [trade])
    assert v2 == v1


def test_review_calculator_helpers_are_importable():
    from backend.strategy_v2.application.review_calculators import (
        MissedBuySettings, MissedSellSettings, _mean,
    )
    assert _mean([]) == 0.0
    assert _mean([0.01, 0.03]) == 0.02
    assert MissedSellSettings().require_break_prev_low is True
    assert MissedBuySettings(
        last_entry_minute=14 * 60 + 30, order_valid_minutes=10, required_keys=(),
    ).order_valid_minutes == 10


def test_review_parity_runner_executes_all_three_metrics_on_identical_history(review_world):
    from backend.strategy_v2.application.review_parity import ReviewParityRunner

    legacy_data, replay_result, events = review_world
    strategy_set = presets.preset("rs_node_kdj")
    report = ReviewParityRunner().run(
        legacy_data=legacy_data,
        strategy_set=strategy_set,
        trades=replay_result["trades"],
        events=events,
    )
    assert report["same_input"] is True
    assert report["status"] == "parity"
    assert report["summary"]["equal_metrics"] == 3
    assert report["execution"]["native_v2_truth_used_as_legacy_signal"] is False
    assert report["execution"]["signal_adapter"]["adapter_version"] == "1.0.0"
    assert set(report["metrics"]) == {"losses", "missed_buys", "missed_sells"}
