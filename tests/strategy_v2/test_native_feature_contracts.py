from __future__ import annotations

import pytest

from backend.strategy_v2.application.native_feature_contracts import (
    NATIVE_FEATURE_CONTRACTS,
    get_native_feature_contract,
    native_feature_contract_manifest,
)


def test_native_feature_contract_manifest_is_unique() -> None:
    manifest = native_feature_contract_manifest()
    ids = [item.feature_id for item in manifest]
    assert len(ids) == len(set(ids)) == len(NATIVE_FEATURE_CONTRACTS)


def test_completed_15m_aggregation_contract_remains_not_proven() -> None:
    for suffix in ("open", "high", "low", "close", "volume"):
        contract = get_native_feature_contract(f"v1.bond.15m.{suffix}")
        assert contract.input_timeframe == "5m"
        assert contract.output_timeframe == "15m"
        assert contract.input_bar_state == contract.output_bar_state == "completed"
        assert contract.parity == "not_proven"


def test_forming_kdj_contract_is_separate_from_v2_indicator_contract() -> None:
    for name in ("j15l", "k15l", "d15l"):
        contract = get_native_feature_contract(f"v1.bond.{name}")
        assert contract.input_timeframe == "5m"
        assert contract.output_timeframe == "15m"
        assert contract.output_bar_state == "phase_dependent"
        assert contract.parity == "different"
        assert "/3" in contract.formula


def test_v1_volume_ratio_denominator_uses_prior_bars_only() -> None:
    for name in ("vr5", "c15.vr"):
        contract = get_native_feature_contract(f"v1.bond.{name}")
        assert contract.parity == "v1_only"
        assert "prior" in contract.window_semantics
        assert "Current volume is numerator only" in contract.window_semantics


def test_unknown_contract_is_rejected() -> None:
    with pytest.raises(KeyError, match="native_feature_contract_not_found"):
        get_native_feature_contract("v1.bond.not_registered")
