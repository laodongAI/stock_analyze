from __future__ import annotations

import pytest

from backend.stock_analysis.strategy_set_presets import PRESETS
from backend.strategy_v2.application.combo_parity import (
    audit_combo_bindings, load_combo_binding_case,
)
from backend.strategy_v2.application.v1_native_migration import build_contract
from backend.strategy_v2.infrastructure.strategy_repository import content_hash


def _binding_case():
    preset = PRESETS[0]
    definition = preset.to_definition()
    source_digest = content_hash(definition)
    bindings = {}
    resolved = {}
    for kind in ("selection", "buy", "sell", "risk"):
        contract = build_contract(preset, kind, source_version=3)
        contract["source"]["source_digest"] = source_digest
        binding = {
            "asset_id": f"asset-{kind}",
            "version": 2,
            "content_hash": f"hash-{kind}",
        }
        bindings[kind] = binding
        resolved[kind] = {
            **binding,
            "strategy_type": kind,
            "metadata": {"native_contract": contract},
        }
    return {
        "snapshot_id": "suite-snapshot-1",
        "v1": {"strategy_definition": definition, "version": 3},
        "v2": {
            "snapshot": {
                "snapshot_id": "suite-snapshot-1",
                "suite_id": "suite-1",
                "suite_version": 4,
                "suite_hash": "suite-hash-4",
                "bindings": bindings,
            },
            "bound_versions": resolved,
        },
    }


def test_combo_binding_audit_requires_exact_four_immutable_source_bound_versions():
    result = audit_combo_bindings(_binding_case())
    assert result["status"] == "parity"
    assert result["binding_count"] == 4
    assert {item["kind"] for item in result["bindings"]} == {
        "selection", "buy", "sell", "risk",
    }
    assert result["source_version"] == 3
    assert result["snapshot_id"] == "suite-snapshot-1"


def test_combo_binding_audit_rejects_snapshot_version_reference_mismatch():
    case = _binding_case()
    case["v2"]["bound_versions"]["buy"]["version"] = 3
    with pytest.raises(ValueError, match="does not match"):
        audit_combo_bindings(case)


def test_combo_binding_audit_rejects_contract_from_different_v1_source():
    case = _binding_case()
    case["v2"]["bound_versions"]["sell"]["metadata"]["native_contract"]["source"]["strategy_id"] = "other-source"
    with pytest.raises(ValueError, match="exact V1 source"):
        audit_combo_bindings(case)


def test_combo_binding_loader_resolves_real_immutable_version_records():
    case = _binding_case()
    case["v2"]["snapshot"]["snapshot_type"] = "approved"

    class SuiteRepository:
        def get_snapshot(self, snapshot_id):
            assert snapshot_id == "suite-snapshot-1"
            return case["v2"]["snapshot"]

    class StrategyRepository:
        def get_version(self, asset_id, version):
            for item in case["v2"]["bound_versions"].values():
                if item["asset_id"] == asset_id and item["version"] == version:
                    return item
            raise LookupError(asset_id)

        def get_asset(self, asset_id):
            for kind, item in case["v2"]["bound_versions"].items():
                if item["asset_id"] == asset_id:
                    return {"strategy_type": kind}
            raise LookupError(asset_id)

    loaded = load_combo_binding_case(
        SuiteRepository(), StrategyRepository(),
        snapshot_id="suite-snapshot-1",
        strategy_definition=case["v1"]["strategy_definition"],
        strategy_version=3,
    )
    assert audit_combo_bindings(loaded)["status"] == "parity"



def test_combo_execution_parity_requires_same_approved_suite_and_market_snapshots(monkeypatch):
    import backend.strategy_v2.application.combo_parity as module

    binding = _binding_case()
    for version in binding["v2"]["bound_versions"].values():
        contract = version["metadata"]["native_contract"]
        for mapping in contract["rule_mappings"]:
            mapping["status"] = "exact"
        contract["parity"] = {
            "exact": len(contract["rule_mappings"]),
            "different": 0, "unsupported": 0, "status": "proven",
        }
        contract["execution_gate"] = {"status": "approved", "reason": "test"}
        version["metadata"]["native_evaluator_ready"] = True
    component_names = ("selection", "buy", "sell", "risk", "execution")
    components = {
        name: {
            "suite_snapshot_id": "suite-snapshot-1",
            "snapshot_id": "market-snapshot-1",
        }
        for name in component_names
    }
    for name in component_names:
        monkeypatch.setitem(
            module.COMPONENT_RUNNERS, name,
            lambda _case, name=name: {
                "domain": name, "status": "parity", "input_sha256": f"hash-{name}",
            },
        )
    result = module.run_combo_execution_parity({
        "binding": binding,
        "market_snapshot_id": "market-snapshot-1",
        "components": components,
    })
    assert result["status"] == "parity"
    assert result["accepted"] is True
    assert result["binding_audit"]["execution_ready"] is True
    assert result["suite_snapshot_id"] == "suite-snapshot-1"
    assert result["market_snapshot_id"] == "market-snapshot-1"
    assert result["summary"]["parity"] == 5

    components["sell"]["suite_snapshot_id"] = "another-suite"
    with pytest.raises(ValueError, match="approved suite snapshot_id"):
        module.run_combo_execution_parity({
            "binding": binding,
            "market_snapshot_id": "market-snapshot-1",
            "components": components,
        })


def test_combo_contract_audit_preserves_exact_source_json_numeric_types():
    case = _binding_case()
    selection_contract = case["v2"]["bound_versions"]["selection"]["metadata"]["native_contract"]
    assert isinstance(
        selection_contract["legacy_snapshot"]["selection"]["min_hist_days"], int
    )
    assert selection_contract["source"]["source_digest"] == content_hash(
        case["v1"]["strategy_definition"]
    )
    assert audit_combo_bindings(case)["status"] == "parity"
