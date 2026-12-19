from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

import backend.strategy_v2.application.full_replay_parity as module


def _fingerprint():
    return {
        key: hashlib.sha256(key.encode()).hexdigest()
        for key in (
            "market_snapshot_hash", "strategy_parameters_hash",
            "bar_sequence_hash", "execution_parameters_hash",
            "trade_input_hash", "event_input_hash", "review_settings_hash",
            "suite_binding_hash", "bar_component_input_hash", "replay_scope_hash",
        )
    }


def _case():
    start = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
    bars = [
        {
            "timestamp": (start + timedelta(minutes=5 * index)).isoformat(),
            "open": 100.0 + index, "high": 100.5 + index,
            "low": 99.5 + index, "close": 100.2 + index,
            "volume": 1000.0 + index,
            "components": {"bar_index": index},
        }
        for index in range(2)
    ]
    fills_v1 = [
        {"event_key": "entry-1", "quantity": 40, "effective_price": 100.1, "fee": 2.002},
        {"event_key": "entry-1", "quantity": 60, "effective_price": 100.1, "fee": 3.003},
        {"event_key": "exit-1", "quantity": 100, "effective_price": 101.0, "fee": 5.05},
    ]
    fills_v2 = [
        {"event_key": "entry-1", "fill_id": "buy-fill-1", "side": "BUY", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:05:00+00:00", "execution_sequence": 1,
         "quantity": 100, "price": 100.1, "fee": 5.005},
        {"event_key": "exit-1", "fill_id": "sell-fill-1", "side": "SELL", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:10:00+00:00", "execution_sequence": 2,
         "quantity": 100, "price": 101.0, "fee": 5.05},
    ]
    order_events = [
        {"order_key": "entry-order", "event_sequence": 0, "side": "BUY",
         "event": "created", "filled_quantity": 0, "remaining_quantity": 100},
        {"order_key": "entry-order", "event_sequence": 1, "side": "BUY",
         "event": "filled", "filled_quantity": 100, "remaining_quantity": 0},
        {"order_key": "exit-order", "event_sequence": 0, "side": "SELL",
         "event": "created", "filled_quantity": 0, "remaining_quantity": 100},
        {"order_key": "exit-order", "event_sequence": 1, "side": "SELL",
         "event": "filled", "filled_quantity": 100, "remaining_quantity": 0},
    ]
    ledger = {
        "cash": 10000.0, "position_quantity": 0, "market_value": 0.0,
        "total_fees": 10.055, "net_asset_value": 10000.0, "total_pnl": 0.0,
    }
    fingerprint = _fingerprint()
    binding = {"snapshot_id": "suite-snapshot-1"}
    replay_scope = {"code": "123001", "timeframe": "5m", "run_id": "run-1",
                    "start": start.isoformat(),
                    "end": (start + timedelta(minutes=5)).isoformat()}
    fingerprint["suite_binding_hash"] = module._sha256(binding)
    fingerprint["replay_scope_hash"] = module._sha256(replay_scope)
    fingerprint["bar_component_input_hash"] = module._sha256(
        [item["components"] for item in bars]
    )
    canonical_timestamps = json.dumps(
        [item["timestamp"] for item in bars],
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    fingerprint["bar_sequence_hash"] = hashlib.sha256(
        canonical_timestamps.encode()
    ).hexdigest()
    selection_events = [{
        "bar_timestamp": bars[0]["timestamp"],
        "snapshot_id": "market-snapshot-1",
        "candidate_count": 318,
        "selected_codes": [f"{123001 + index:06d}" for index in range(10)],
    }]
    return {
        "binding": binding,
        "replay_scope": replay_scope,
        "market_snapshot_id": "market-snapshot-1",
        "input_fingerprint": fingerprint,
        "bars": bars,
        "v1_fills": fills_v1,
        "v2_fills": fills_v2,
        "v1_selection_events": selection_events,
        "v2_selection_events": [dict(event, selected_codes=list(event["selected_codes"])) for event in selection_events],
        "v1_order_events": order_events,
        "v2_order_events": order_events,
        "v1_economic_ledger": ledger,
        "v2_economic_ledger": ledger,
        "v1_review": {"losses": [], "missed_buys": [], "missed_sells": []},
        "v2_review": {"losses": [], "missed_buys": [], "missed_sells": []},
        "v2_fifo_reconstruction": {
            "method": "FIFO", "run_id": "run-1", "snapshot_id": "suite-snapshot-1",
            "timeframe": "5m",
            "closed_trade_lots": [{
                "entry_fill_id": "buy-fill-1", "exit_fill_id": "sell-fill-1",
                "quantity": 100, "code": "123001", "run_id": "run-1",
                "snapshot_id": "suite-snapshot-1", "timeframe": "5m",
                "pnl": 79.945, "entry_fee": 5.005, "exit_fee": 5.05,
            }],
            "open_lots": [],
            "summary": {
                "buy_quantity": 100, "sell_quantity": 100,
                "closed_quantity": 100, "open_quantity": 0,
                "closed_trade_lots": 1, "open_lots": 0,
            },
            "storage_reconciliation": {"balanced": True, "differences": []},
            "storage_lot_count": 1, "storage_allocation_count": 1,
        },
    }


def _patch_combo(monkeypatch):
    def run(payload):
        index = payload["components"]["bar_index"]
        return {
            "status": "parity",
            "input_fingerprint": f"bar-{index}",
            "summary": {"parity": 5, "diverged": 0, "execution_error": 0, "not_proven": 0},
            "components": {
                name: {"status": "parity"}
                for name in ("selection", "buy", "sell", "risk", "execution")
            },
        }
    monkeypatch.setattr(module, "run_combo_execution_parity", run)


def test_full_replay_parity_compares_all_bars_orders_partial_fills_ledger_and_review(monkeypatch):
    _patch_combo(monkeypatch)
    result = module.run_full_replay_parity(_case())

    assert result["status"] == "parity"
    assert result["accepted"] is True
    assert result["fifo_accounting"]["status"] == "parity"
    assert result["fifo_accounting"]["method"] == "FIFO"
    assert result["fifo_accounting"]["closed_trade_lots"] == 1
    assert result["fifo_accounting"]["storage_status"] == "parity"
    assert result["accounting_semantics"]["fifo_lot_storage_verified"] is True
    assert result["bar_count"] == 2
    assert result["fills"]["v1_partial_fill_count"] == 3
    assert result["fills"]["v2_partial_fill_count"] == 2
    assert result["orders"]["difference_count"] == 0
    assert result["economic_ledger"]["status"] == "parity"
    assert result["accounting_semantics"]["v1"] == "weighted_average"
    assert result["accounting_semantics"]["v2"] == "fifo_reconstructed_from_immutable_fill_stream"
    assert result["accounting_semantics"]["fifo_reconstruction_verified"] is True
    assert result["accounting_semantics"]["lot_cost_method_equivalent"] is False


def test_full_replay_parity_detects_partial_fill_quantity_divergence(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v2_fills"][0]["quantity"] = 99

    result = module.run_full_replay_parity(case)

    assert result["status"] == "diverged"
    assert result["fills"]["status"] == "diverged"


def test_full_replay_parity_is_not_proven_when_lifecycle_or_fill_evidence_is_missing(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v1_fills"] = []
    case["v2_fills"] = []
    case["v1_order_events"] = []
    case["v2_order_events"] = []

    result = module.run_full_replay_parity(case)

    assert result["status"] == "not_proven"
    assert result["fills"]["status"] == "insufficient_data"
    assert result["orders"]["status"] == "insufficient_data"


def test_full_replay_parity_rejects_duplicate_or_out_of_order_bars(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["bars"][1]["timestamp"] = case["bars"][0]["timestamp"]

    with pytest.raises(ValueError, match="strictly increasing"):
        module.run_full_replay_parity(case)


def test_full_replay_parity_requires_every_shared_input_fingerprint(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["input_fingerprint"].pop("market_snapshot_hash")

    with pytest.raises(ValueError, match="fingerprint missing"):
        module.run_full_replay_parity(case)



def test_full_replay_parity_rejects_forged_bar_sequence_fingerprint(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["input_fingerprint"]["bar_sequence_hash"] = "0" * 64

    with pytest.raises(ValueError, match="does not match"):
        module.run_full_replay_parity(case)



def test_full_replay_parity_rejects_cross_bar_fill_regression(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    lifecycle = [
        {"order_key": "order-x", "event_sequence": 0, "bar_timestamp": "2026-12-15T02:00:00+00:00",
         "side": "BUY", "event": "created", "status": "pending",
         "requested_quantity": 100, "filled_quantity": 0, "remaining_quantity": 100},
        {"order_key": "order-x", "event_sequence": 1, "bar_timestamp": "2026-12-15T02:05:00+00:00",
         "side": "BUY", "event": "partial", "status": "partial",
         "requested_quantity": 100, "filled_quantity": 60, "remaining_quantity": 40},
        {"order_key": "order-x", "event_sequence": 2, "bar_timestamp": "2026-12-15T02:10:00+00:00",
         "side": "BUY", "event": "partial", "status": "partial",
         "requested_quantity": 100, "filled_quantity": 50, "remaining_quantity": 50},
    ]
    case["v1_order_events"] = lifecycle
    case["v2_order_events"] = lifecycle

    with pytest.raises(ValueError, match="fill progress regressed"):
        module.run_full_replay_parity(case)


def test_full_replay_parity_rejects_events_after_terminal_order_state(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    lifecycle = [
        {"order_key": "order-x", "event_sequence": 0, "side": "BUY",
         "event": "filled", "status": "filled", "filled_quantity": 100, "remaining_quantity": 0},
        {"order_key": "order-x", "event_sequence": 1, "side": "BUY",
         "event": "partial", "status": "partial", "filled_quantity": 100, "remaining_quantity": 0},
    ]
    case["v1_order_events"] = lifecycle
    case["v2_order_events"] = lifecycle

    with pytest.raises(ValueError, match="after terminal state"):
        module.run_full_replay_parity(case)



def test_full_replay_parity_rejects_changed_suite_binding_and_replay_scope(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["binding"] = {"snapshot_id": "different-suite-snapshot"}
    with pytest.raises(ValueError, match="suite_binding_hash"):
        module.run_full_replay_parity(case)

    case = _case()
    case["replay_scope"]["timeframe"] = "15m"
    with pytest.raises(ValueError, match="replay_scope_hash"):
        module.run_full_replay_parity(case)


def test_full_replay_parity_rejects_changed_shared_bar_component_inputs(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["bars"][0]["components"]["bar_index"] = 99

    with pytest.raises(ValueError, match="bar_component_input_hash"):
        module.run_full_replay_parity(case)



def test_full_replay_parity_is_not_proven_without_both_top10_selection_snapshots(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v1_selection_events"] = []
    case["v2_selection_events"] = []

    result = module.run_full_replay_parity(case)

    assert result["status"] == "not_proven"
    assert result["selection"]["status"] == "insufficient_data"


def test_full_replay_parity_detects_top10_selection_divergence(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v2_selection_events"][0]["selected_codes"][0] = "999999"

    result = module.run_full_replay_parity(case)

    assert result["status"] == "diverged"
    assert result["selection"]["status"] == "diverged"


def test_full_replay_parity_does_not_prove_partial_top10_selection_evidence(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v1_selection_events"][0]["selected_codes"] = ["123001"]

    result = module.run_full_replay_parity(case)

    assert result["status"] == "not_proven"
    assert result["selection"]["status"] == "insufficient_data"



def test_full_replay_parity_marks_missing_v2_selection_counterpart_unproven(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v2_selection_events"] = []

    result = module.run_full_replay_parity(case)

    assert result["status"] == "not_proven"
    assert result["selection"]["status"] == "insufficient_data"



def test_full_replay_parity_normalizes_lifecycle_timestamps_across_timezones(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case.pop("v2_fifo_reconstruction")
    case["v1_order_events"] = [
        {
            "order_key": "order-x", "event_sequence": 0,
            "bar_timestamp": "2026-12-15T10:00:00+08:00",
            "side": "BUY", "event": "created", "status": "pending",
            "requested_quantity": 100, "filled_quantity": 0, "remaining_quantity": 100,
        },
        {
            "order_key": "order-x", "event_sequence": 1,
            "bar_timestamp": "2026-12-15T10:05:00+08:00",
            "side": "BUY", "event": "filled", "status": "filled",
            "requested_quantity": 100, "filled_quantity": 100, "remaining_quantity": 0,
        },
    ]
    case["v2_order_events"] = [
        {
            **case["v1_order_events"][0],
            "bar_timestamp": "2026-12-15T02:00:00+00:00",
        },
        {
            **case["v1_order_events"][1],
            "bar_timestamp": "2026-12-15T02:05:00+00:00",
        },
    ]

    result = module.run_full_replay_parity(case)

    assert result["orders"]["status"] == "parity"
    assert result["status"] == "not_proven"
    assert result["fifo_accounting"]["status"] == "insufficient_data"



def test_full_replay_parity_never_claims_fifo_without_reconstruction(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case.pop("v2_fifo_reconstruction")
    result = module.run_full_replay_parity(case)

    assert result["accepted"] is False
    assert result["status"] == "not_proven"
    assert result["fifo_accounting"]["status"] == "insufficient_data"
    assert "did not return its FIFO trade reconstruction" in result["fifo_accounting"]["reason"]



def test_full_replay_parity_detects_fifo_lot_quantity_not_reconciled_to_fills(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v2_fifo_reconstruction"]["closed_trade_lots"][0]["quantity"] = 99

    result = module.run_full_replay_parity(case)

    assert result["fifo_accounting"]["status"] == "diverged"
    assert result["status"] == "diverged"
    assert result["fifo_accounting"]["reason"] == (
        "FIFO lot lineage/quantity/fee/PnL does not reconcile to the ordered fill stream."
    )


def test_full_replay_parity_rejects_fifo_reconstruction_from_another_snapshot(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v2_fifo_reconstruction"]["snapshot_id"] = "another-snapshot"

    result = module.run_full_replay_parity(case)

    assert result["fifo_accounting"]["status"] == "insufficient_data"
    assert result["status"] == "not_proven"



def test_fifo_parity_enforces_oldest_entry_fill_consumption_order(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v2_fills"] = [
        {"event_key": "buy-1", "fill_id": "buy-fill-1", "side": "BUY", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:05:00+00:00", "execution_sequence": 1,
         "quantity": 10, "price": 100, "fee": 1},
        {"event_key": "buy-2", "fill_id": "buy-fill-2", "side": "BUY", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:10:00+00:00", "execution_sequence": 2,
         "quantity": 10, "price": 102, "fee": 1.02},
        {"event_key": "sell-1", "fill_id": "sell-fill-1", "side": "SELL", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:15:00+00:00", "execution_sequence": 3,
         "quantity": 15, "price": 105, "fee": 1.575},
    ]
    case["v2_fifo_reconstruction"] = {
        "method": "FIFO", "run_id": "run-1", "snapshot_id": "suite-snapshot-1",
        "timeframe": "5m",
        "closed_trade_lots": [
            {"entry_fill_id": "buy-fill-1", "exit_fill_id": "sell-fill-1",
             "quantity": 10, "code": "123001", "run_id": "run-1",
             "snapshot_id": "suite-snapshot-1", "timeframe": "5m", "pnl": 47.95, "entry_fee": 1, "exit_fee": 1.05},
            {"entry_fill_id": "buy-fill-2", "exit_fill_id": "sell-fill-1",
             "quantity": 5, "code": "123001", "run_id": "run-1",
             "snapshot_id": "suite-snapshot-1", "timeframe": "5m", "pnl": 13.965, "entry_fee": 0.51, "exit_fee": 0.525},
        ],
        "open_lots": [{
            "entry_fill_id": "buy-fill-2", "symbol": "123001", "remaining_quantity": 5,
            "remaining_cost": 510.51, "run_id": "run-1",
            "snapshot_id": "suite-snapshot-1", "timeframe": "5m",
        }],
        "summary": {
            "buy_quantity": 20, "sell_quantity": 15, "closed_quantity": 15,
            "open_quantity": 5, "closed_trade_lots": 2, "open_lots": 1,
        },
    }

    result = module.run_full_replay_parity(case)

    assert result["fifo_accounting"]["status"] == "parity"
    assert result["fifo_accounting"]["closed_trade_lots"] == 2
    assert result["fifo_accounting"]["open_lots"] == 1


def test_fifo_parity_rejects_lifo_entry_allocation(monkeypatch):
    _patch_combo(monkeypatch)
    case = _case()
    case["v2_fills"] = [
        {"event_key": "buy-1", "fill_id": "buy-fill-1", "side": "BUY", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:05:00+00:00", "execution_sequence": 1,
         "quantity": 10, "price": 100, "fee": 1},
        {"event_key": "buy-2", "fill_id": "buy-fill-2", "side": "BUY", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:10:00+00:00", "execution_sequence": 2,
         "quantity": 10, "price": 102, "fee": 1.02},
        {"event_key": "sell-1", "fill_id": "sell-fill-1", "side": "SELL", "symbol": "123001",
         "bar_timestamp": "2026-12-15T02:15:00+00:00", "execution_sequence": 3,
         "quantity": 15, "price": 105, "fee": 1.575},
    ]
    fifo = case["v2_fifo_reconstruction"]
    fifo["closed_trade_lots"] = [
        {"entry_fill_id": "buy-fill-2", "exit_fill_id": "sell-fill-1",
         "quantity": 10, "code": "123001", "run_id": "run-1",
         "snapshot_id": "suite-snapshot-1", "timeframe": "5m", "pnl": 28.93, "entry_fee": 1.02, "exit_fee": 1.05},
        {"entry_fill_id": "buy-fill-1", "exit_fill_id": "sell-fill-1",
         "quantity": 5, "code": "123001", "run_id": "run-1",
         "snapshot_id": "suite-snapshot-1", "timeframe": "5m", "pnl": 23.975, "entry_fee": 0.5, "exit_fee": 0.525},
    ]
    fifo["open_lots"] = [{
        "entry_fill_id": "buy-fill-1", "remaining_quantity": 5,
        "remaining_cost": 500.5, "run_id": "run-1",
        "snapshot_id": "suite-snapshot-1", "timeframe": "5m",
    }]
    fifo["summary"] = {
        "buy_quantity": 20, "sell_quantity": 15, "closed_quantity": 15,
        "open_quantity": 5, "closed_trade_lots": 2, "open_lots": 1,
    }

    result = module.run_full_replay_parity(case)

    assert result["fifo_accounting"]["status"] == "diverged"
    assert result["status"] == "diverged"



def test_schema_v2_fingerprint_binds_feature_node_provider_alignment_and_runtime_contracts():
    case = _case()
    fingerprint_evidence = {
        "market_snapshot": {"as_of": "2026-12-15T02:00:00+00:00"},
        "strategy_parameters": {"buy_version": 3},
        "execution_parameters": {"fee_rate": 0.0005},
        "trade_inputs": {"cash": 100000},
        "event_inputs": {"events": []},
        "review_settings": {"mfe_mae": True},
    }
    contract_evidence = {
        "feature_specs": {"macd_hist": {"semantic_version": "1.0.0", "unit": "price"}},
        "node_contracts": {"indicator.macd_hist.gt@1": {"contract_hash": "a" * 64}},
        "provider_capabilities": {"provider_id": "eastmoney", "revision": "1"},
        "cross_asset_alignment": {"alignment_id": "b" * 64, "mode": "exact"},
        "runtime_versions": {"indicator_service": "v2-indicators-2"},
    }
    bars = [{key: value for key, value in row.items() if key != "components"} for row in case["bars"]]
    fingerprint = {
        "fingerprint_schema_version": 2,
        "contract_binding_status": "complete",
        **_fingerprint(),
        "market_snapshot_hash": module._sha256(fingerprint_evidence["market_snapshot"]),
        "strategy_parameters_hash": module._sha256(fingerprint_evidence["strategy_parameters"]),
        "execution_parameters_hash": module._sha256(fingerprint_evidence["execution_parameters"]),
        "trade_input_hash": module._sha256(fingerprint_evidence["trade_inputs"]),
        "event_input_hash": module._sha256(fingerprint_evidence["event_inputs"]),
        "review_settings_hash": module._sha256(fingerprint_evidence["review_settings"]),
        "bar_content_hash": module._sha256(bars),
        "feature_spec_contract_hash": module._sha256(contract_evidence["feature_specs"]),
        "node_contract_manifest_hash": module._sha256(contract_evidence["node_contracts"]),
        "provider_capability_hash": module._sha256(contract_evidence["provider_capabilities"]),
        "cross_asset_alignment_hash": module._sha256(contract_evidence["cross_asset_alignment"]),
        "runtime_versions_hash": module._sha256(contract_evidence["runtime_versions"]),
    }
    case["fingerprint_evidence"] = fingerprint_evidence
    case["contract_evidence"] = contract_evidence
    module._validate_v2_contract_fingerprint(case, fingerprint)

    contract_evidence["feature_specs"]["macd_hist"]["semantic_version"] = "2.0.0"
    with pytest.raises(ValueError, match="feature_spec_contract_hash"):
        module._validate_v2_contract_fingerprint(case, fingerprint)
