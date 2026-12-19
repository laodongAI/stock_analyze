from __future__ import annotations

import pandas as pd

from backend.stock_analysis.strategy_set_presets import PRESETS
from backend.stock_analysis.strategy_set_rules import FRAME_COLUMNS
from backend.strategy_v2.application.entry_exit_parity import (
    run_buy_state_parity,
    run_sell_state_parity,
)
from backend.strategy_v2.application.v1_native_migration import build_contract


def _v1_frame(**overrides):
    row = {column: 0.0 for column in FRAME_COLUMNS}
    row.update({
        "dt": "2026-12-14T10:00:00+08:00",
        "phase": "AT",
        "mod": 600,
        "idx_regime15": "green",
        "idx_available": 1,
        "pd_turn_mods": [],
    })
    row.update(overrides)
    return [row]


def _v2_features(**overrides):
    values = {
        "phase": "AT",
        "mod": 600,
        "close": 0.0,
        "idx_available": 1,
        "idx_regime15": "green",
        "idx_hist5": 0.0,
        "idx_hist5_prev": 0.0,
        "idx_vr15": 0.0,
    }
    values.update(overrides)
    keys = list(values)
    values["__meta__"] = {
        "closed_bar": True,
        "fresh": True,
        "validity": "valid",
        "warmup_complete": True,
        "source": "frozen-parity-fixture",
        "source_revision": "r1",
        "price_basis": "raw",
        "timeframe": "5m",
        "bar_timestamp": "2026-12-14T10:00:00+08:00",
        "as_of": "2026-12-14T10:00:00+08:00",
        "feature_validity": {key: True for key in keys},
        "feature_fresh": {key: True for key in keys},
        "feature_warmup_complete": {key: True for key in keys},
    }
    return values


def test_buy_parity_calls_v1_rule_engine_and_native_v2_gate_on_same_snapshot():
    preset = PRESETS[0]
    contract = build_contract(preset, "buy")
    row = _v1_frame(mod=600, j15l=0.0, k15l=0.0)[0]
    result = run_buy_state_parity({
        "snapshot_id": "market-snapshot-001",
        "symbol": "123001",
        "state": {"filled_stage": 0},
        "v1": {
            "strategy_definition": preset.to_definition(),
            "parameters": preset.rules.to_dict(),
            "decision_frame": [row],
        },
        "v2": {"contract": contract, "features": _v2_features(**row)},
    })
    assert result["same_input"] is True
    assert result["status"] == "parity"
    assert result["outputs"]["v1"]["reason_code"] == "MARKET_GATE_BLOCKED"
    assert result["outputs"]["v2"]["reason_code"] == "MARKET_GATE_BLOCKED"
    assert result["acceptance_scope"] == "entry_stage_trigger_and_tranche_target"


def test_buy_parity_matches_real_v1_and_v2_first_tranche_trigger():
    preset = PRESETS[0]
    contract = build_contract(preset, "buy")
    v1_row = _v1_frame(
        mod=600, idx_regime15="red", idx_available=1,
        j15l=0.0, j15l_prev=0.0, k15l=0.0, k15l_prev=0.0,
    )[0]
    result = run_buy_state_parity({
        "snapshot_id": "market-snapshot-buy-positive",
        "symbol": "123001",
        "state": {"filled_stage": 0},
        "v1": {
            "strategy_definition": preset.to_definition(),
            "parameters": preset.rules.to_dict(),
            "decision_frame": [v1_row],
        },
        "v2": {"contract": contract, "features": _v2_features(**v1_row)},
    })
    assert result["same_input"] is True
    assert result["status"] == "parity"
    assert result["outputs"]["v1"]["action"] == "BUY"
    assert result["outputs"]["v2"]["action"] == "BUY"
    assert result["outputs"]["v1"]["tranche_ratio"] == result["outputs"]["v2"]["tranche_ratio"]


def test_buy_parity_matches_second_tranche_confirmation():
    preset = PRESETS[0]
    contract = build_contract(preset, "buy")
    v1_row = _v1_frame(
        mod=600, idx_regime15="red", idx_available=1,
        c15_age=0.0, c15_j=10.0, c15_j_prev=5.0,
        c15_k=10.0, c15_k_prev=5.0,
        c15_close=101.0, c15_open=99.0, c15_close_prev=100.0,
        c15_vr=1.5, close=101.0, open=99.0, prev_close5=100.0, vr5=1.5,
    )[0]
    result = run_buy_state_parity({
        "snapshot_id": "market-snapshot-buy-stage-2",
        "symbol": "123001",
        "state": {"filled_stage": 1},
        "v1": {
            "strategy_definition": preset.to_definition(),
            "parameters": preset.rules.to_dict(),
            "decision_frame": [v1_row],
        },
        "v2": {"contract": contract, "features": _v2_features(**v1_row)},
    })
    assert result["status"] == "parity"
    assert result["outputs"]["v1"]["reason_code"] == "ENTRY_STAGE_2_CONFIRMED"
    assert result["outputs"]["v2"]["reason_code"] == "ENTRY_STAGE_2_CONFIRMED"


def test_buy_parity_matches_final_tranche_stock_strength_and_ma_gate():
    preset = PRESETS[0]
    contract = build_contract(preset, "buy")
    v1_row = _v1_frame(
        mod=600, idx_regime15="red", idx_available=1,
        stk_day_ret=0.02, stk_ret3=0.01, stk_hist15=0.0,
        c15_close=101.0, c15_ma20=100.0,
    )[0]
    result = run_buy_state_parity({
        "snapshot_id": "market-snapshot-buy-stage-3",
        "symbol": "123001",
        "state": {"filled_stage": 2},
        "v1": {
            "strategy_definition": preset.to_definition(),
            "parameters": preset.rules.to_dict(),
            "decision_frame": [v1_row],
        },
        "v2": {"contract": contract, "features": _v2_features(**v1_row)},
    })
    assert result["status"] == "parity"
    assert result["outputs"]["v1"]["reason_code"] == "ENTRY_STAGE_3_CONFIRMED"
    assert result["outputs"]["v2"]["reason_code"] == "ENTRY_STAGE_3_CONFIRMED"


def test_sell_parity_calls_v1_session_exit_and_native_v2_hard_stop():
    preset = PRESETS[0]
    contract = build_contract(preset, "sell")
    result = run_sell_state_parity({
        "snapshot_id": "market-snapshot-002",
        "symbol": "123001",
        "state": {
            "quantity": 100,
            "average_entry_price": 100.0,
            "unrealized_pnl_pct": -1.6,
            "hold_bars": 1,
        },
        "v1": {
            "strategy_definition": preset.to_definition(),
            "decision_frame": _v1_frame(close=98.4, mod=600),
        },
        "v2": {
            "contract": contract,
            "features": _v2_features(mod=600, close=98.4),
        },
    })
    assert result["same_input"] is True
    assert result["status"] == "parity"
    assert result["outputs"]["v1"] == {
        "action": "EXIT", "reason_code": "HARD_STOP", "exit_ratio": 1.0,
    }
    assert result["outputs"]["v2"] == {
        "action": "EXIT", "reason_code": "HARD_STOP", "exit_ratio": 1.0,
    }


def test_sell_parity_matches_v1_take_profit_priority_over_force_exit_and_max_hold():
    preset = PRESETS[0]
    definition = preset.to_definition()
    definition["rules"]["take_profit_pct"] = 0.01
    modified = type(preset).from_definition(definition)
    definition = modified.to_definition()
    contract = build_contract(modified, "sell")
    result = run_sell_state_parity({
        "snapshot_id": "market-snapshot-sell-priority",
        "symbol": "123001",
        "state": {
            "quantity": 100,
            "average_entry_price": 100.0,
            "unrealized_pnl_pct": 2.0,
            "hold_bars": 30,
        },
        "v1": {
            "strategy_definition": definition,
            "decision_frame": _v1_frame(close=102.0, mod=900),
        },
        "v2": {
            "contract": contract,
            "features": _v2_features(mod=900, close=102.0),
        },
    })
    assert result["same_input"] is True
    assert result["status"] == "parity"
    assert result["outputs"]["v1"]["reason_code"] == "TAKE_PROFIT"
    assert result["outputs"]["v2"]["reason_code"] == "TAKE_PROFIT"


def test_buy_parity_rejects_parameters_not_bound_to_frozen_v1_definition():
    preset = PRESETS[0]
    parameters = preset.rules.to_dict()
    parameters["stop_loss_pct"] = 0.03
    result = run_buy_state_parity({
        "snapshot_id": "market-snapshot-003",
        "symbol": "123001",
        "state": {"filled_stage": 0},
        "v1": {
            "strategy_definition": preset.to_definition(),
            "parameters": parameters,
            "decision_frame": _v1_frame(),
        },
        "v2": {
            "contract": build_contract(preset, "buy"),
            "features": _v2_features(),
        },
    })
    assert result["status"] == "execution_error"
    assert "do not match" in result["errors"]["v1"]["message"]



def test_second_tranche_remains_eligible_after_initial_entry_window():
    preset = PRESETS[0]
    contract = build_contract(preset, "buy")
    v1_row = _v1_frame(
        dt="2026-12-14T15:00:00+08:00", mod=900, idx_regime15="red", idx_available=1,
        c15_age=0.0, c15_j=10.0, c15_j_prev=5.0,
        c15_k=10.0, c15_k_prev=5.0,
        c15_close=101.0, c15_open=99.0, c15_close_prev=100.0,
        c15_vr=1.5, close=101.0, open=99.0, prev_close5=100.0, vr5=1.5,
    )[0]
    features = _v2_features(**v1_row)
    features["mod"] = 900
    features["__meta__"]["bar_timestamp"] = "2026-12-14T15:00:00+08:00"
    features["__meta__"]["as_of"] = "2026-12-14T15:00:00+08:00"
    result = run_buy_state_parity({
        "snapshot_id": "market-snapshot-buy-stage-2-after-window",
        "symbol": "123001",
        "state": {"filled_stage": 1},
        "v1": {
            "strategy_definition": preset.to_definition(),
            "parameters": preset.rules.to_dict(),
            "decision_frame": [v1_row],
        },
        "v2": {"contract": contract, "features": features},
    })
    assert result["status"] == "parity"
    assert result["outputs"]["v1"]["action"] == "BUY"
    assert result["outputs"]["v2"]["action"] == "BUY"
    assert result["outputs"]["v1"]["reason_code"] == "ENTRY_STAGE_2_CONFIRMED"
    assert result["outputs"]["v2"]["reason_code"] == "ENTRY_STAGE_2_CONFIRMED"



def test_first_tranche_reports_rule_failure_before_market_gate_and_time_window():
    preset = PRESETS[0]
    contract = build_contract(preset, "buy")
    v1_row = _v1_frame(
        dt="2026-12-14T15:00:00+08:00", mod=900,
        idx_regime15="green", idx_available=1, j15l=90.0, k15l=90.0,
    )[0]
    features = _v2_features(**v1_row)
    features["__meta__"]["bar_timestamp"] = "2026-12-14T15:00:00+08:00"
    features["__meta__"]["as_of"] = "2026-12-14T15:00:00+08:00"
    result = run_buy_state_parity({
        "snapshot_id": "market-snapshot-buy-stage-1-priority",
        "symbol": "123001",
        "state": {"filled_stage": 0},
        "v1": {
            "strategy_definition": preset.to_definition(),
            "parameters": preset.rules.to_dict(),
            "decision_frame": [v1_row],
        },
        "v2": {"contract": contract, "features": features},
    })
    assert result["status"] == "parity"
    assert result["outputs"]["v1"]["reason_code"] == "ENTRY_STAGE_1_NOT_CONFIRMED"
    assert result["outputs"]["v2"]["reason_code"] == "ENTRY_STAGE_1_NOT_CONFIRMED"
