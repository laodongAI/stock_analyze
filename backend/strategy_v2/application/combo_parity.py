"""Four-version suite binding and five-domain combo parity gate.

A combo is accepted only when its immutable V2 snapshot binds the exact four V1
source versions and every component's production V1/native V2 same-input adapter
reports parity. This is decision-domain parity; paper-ledger lifecycle parity is
reported separately and is not inferred from signal equality.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from backend.stock_analysis.strategy_set_presets import StrategySet
from backend.strategy_v2.application.entry_exit_parity import (
    run_buy_state_parity, run_sell_state_parity,
)
from backend.strategy_v2.application.execution_parity import run_execution_bar_parity
from backend.strategy_v2.application.risk_policy_parity import run_risk_policy_parity
from backend.strategy_v2.application.selection_top10_parity import run_selection_top10_parity
from backend.strategy_v2.application.v1_native_migration import build_contract_from_definition
from backend.strategy_v2.domain.strategy_contracts import validate_native_contract
from backend.strategy_v2.infrastructure.strategy_repository import content_hash


COMPONENT_RUNNERS = {
    "selection": run_selection_top10_parity,
    "buy": run_buy_state_parity,
    "sell": run_sell_state_parity,
    "risk": run_risk_policy_parity,
    "execution": run_execution_bar_parity,
}
REQUIRED_BINDINGS = ("selection", "buy", "sell", "risk")


def load_combo_binding_case(
    suite_repository: Any,
    strategy_repository: Any,
    *,
    snapshot_id: str,
    strategy_definition: Mapping[str, Any],
    strategy_version: int,
) -> dict[str, Any]:
    """Resolve actual immutable V2 versions and asset types for a stored suite snapshot."""
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise ValueError("snapshot_id is required")
    snapshot = suite_repository.get_snapshot(snapshot_id)
    if snapshot.get("snapshot_type") != "approved":
        raise ValueError("combo execution parity requires an approved frozen suite snapshot")
    bindings = snapshot.get("bindings")
    if not isinstance(bindings, Mapping) or set(bindings) != set(REQUIRED_BINDINGS):
        raise ValueError("stored suite snapshot does not contain exactly four strategy bindings")
    resolved = {}
    for kind in REQUIRED_BINDINGS:
        binding = bindings[kind]
        if not isinstance(binding, Mapping):
            raise ValueError(f"stored {kind} binding is invalid")
        version = strategy_repository.get_version(
            str(binding["asset_id"]), int(binding["version"]),
        )
        asset = strategy_repository.get_asset(str(binding["asset_id"]))
        if (
            version.get("content_hash") != binding.get("content_hash")
            or asset.get("strategy_type") != kind
        ):
            raise ValueError(f"stored {kind} binding failed immutable asset/version verification")
        resolved[kind] = {**version, "strategy_type": asset["strategy_type"]}
    return {
        "snapshot_id": snapshot_id,
        "v1": {
            "strategy_definition": dict(strategy_definition),
            "version": int(strategy_version),
        },
        "v2": {"snapshot": snapshot, "bound_versions": resolved},
    }


def audit_combo_bindings(case: Mapping[str, Any]) -> dict[str, Any]:
    """Prove the frozen V2 suite points to the four exact native V1-derived versions."""
    if not isinstance(case, Mapping):
        raise TypeError("combo binding case must be a mapping")
    v1 = case.get("v1")
    v2 = case.get("v2")
    if not isinstance(v1, Mapping) or not isinstance(v2, Mapping):
        raise ValueError("combo binding parity requires V1 and V2 evidence")
    definition = v1.get("strategy_definition")
    snapshot = v2.get("snapshot")
    bound_versions = v2.get("bound_versions")
    if not isinstance(definition, Mapping) or not isinstance(snapshot, Mapping):
        raise ValueError("combo binding parity requires the V1 definition and frozen V2 snapshot")
    if not isinstance(bound_versions, Mapping):
        raise ValueError("combo binding parity requires the four resolved immutable version records")
    snapshot_id = str(snapshot.get("snapshot_id") or case.get("snapshot_id") or "")
    if not snapshot_id:
        raise ValueError("combo binding parity requires snapshot_id")
    if snapshot.get("snapshot_type") is not None and snapshot.get("snapshot_type") != "approved":
        raise ValueError("combo execution parity requires an approved frozen suite snapshot")
    bindings = snapshot.get("bindings")
    if not isinstance(bindings, Mapping) or set(bindings) != set(REQUIRED_BINDINGS):
        raise ValueError("V2 frozen snapshot must contain exactly selection/buy/sell/risk bindings")
    if set(bound_versions) != set(REQUIRED_BINDINGS):
        raise ValueError("resolved V2 versions must contain exactly four strategy types")

    preset = StrategySet.from_definition(dict(definition))
    source_version = int(v1.get("version", 1))
    source_digest = content_hash(dict(definition))
    checks = []
    for kind in REQUIRED_BINDINGS:
        binding = bindings[kind]
        version_record = bound_versions[kind]
        if not isinstance(binding, Mapping) or not isinstance(version_record, Mapping):
            raise ValueError(f"invalid {kind} version binding evidence")
        expected = {
            "asset_id": str(binding.get("asset_id") or ""),
            "version": int(binding.get("version") or 0),
            "content_hash": str(binding.get("content_hash") or ""),
        }
        actual = {
            "asset_id": str(version_record.get("asset_id") or ""),
            "version": int(version_record.get("version") or 0),
            "content_hash": str(version_record.get("content_hash") or ""),
        }
        if expected != actual or not expected["asset_id"] or expected["version"] < 1 or not expected["content_hash"]:
            raise ValueError(f"{kind} snapshot binding does not match its resolved immutable version")
        if version_record.get("strategy_type") != kind:
            raise ValueError(f"{kind} binding resolves to wrong strategy type")
        metadata = version_record.get("metadata")
        contract = metadata.get("native_contract") if isinstance(metadata, Mapping) else None
        if not isinstance(contract, Mapping):
            raise ValueError(f"{kind} immutable version is missing native_contract")
        validate_native_contract(kind, contract)
        expected_contract = build_contract_from_definition(
            definition, kind, source_version=source_version,
        )
        expected_contract["source"]["source_digest"] = source_digest
        actual_contract = json.loads(json.dumps(dict(contract), ensure_ascii=False))
        expected_comparison = json.loads(json.dumps(expected_contract, ensure_ascii=False))
        for normalized in (actual_contract, expected_comparison):
            normalized["parity"] = {"status": "normalized"}
            normalized["execution_gate"] = {"status": "normalized"}
            for mapping in normalized.get("rule_mappings", []):
                mapping["status"] = "normalized"
        if content_hash(actual_contract) != content_hash(expected_comparison):
            raise ValueError(f"{kind} native contract differs from the exact V1 source definition")
        parity = contract.get("parity", {})
        gate = contract.get("execution_gate", {})
        mappings = contract.get("rule_mappings", [])
        proven = (
            isinstance(parity, Mapping)
            and parity.get("status") == "proven"
            and isinstance(parity.get("exact"), int)
            and not isinstance(parity.get("exact"), bool)
            and parity.get("exact") == len(mappings)
            and isinstance(parity.get("different"), int)
            and not isinstance(parity.get("different"), bool)
            and parity.get("different") == 0
            and isinstance(parity.get("unsupported"), int)
            and not isinstance(parity.get("unsupported"), bool)
            and parity.get("unsupported") == 0
            and len(mappings) > 0
            and all(item.get("status") == "exact" for item in mappings)
            and isinstance(gate, Mapping) and gate.get("status") == "approved"
            and metadata.get("native_evaluator_ready") is True
        )
        if parity.get("status") == "proven" and not proven:
            raise ValueError(f"{kind} claims proven parity without a complete approved execution gate")
        if parity.get("status") != "proven" and (
            metadata.get("native_evaluator_ready") is True
            or (isinstance(gate, Mapping) and gate.get("status") == "approved")
        ):
            raise ValueError(f"{kind} has an execution approval without proven parity")
        checks.append({
            "kind": kind, **expected,
            "source_strategy_id": preset.strategy_id,
            "source_version": source_version,
            "source_digest": source_digest,
            "contract_hash": content_hash(dict(contract)),
            "parity_status": parity.get("status"),
            "execution_ready": proven,
        })
    return {
        "status": "parity",
        "same_source_identity": True,
        "snapshot_id": snapshot_id,
        "suite_id": snapshot.get("suite_id"),
        "suite_version": snapshot.get("suite_version"),
        "suite_hash": snapshot.get("suite_hash"),
        "source_strategy_id": preset.strategy_id,
        "source_version": source_version,
        "source_digest": source_digest,
        "binding_count": len(checks),
        "execution_ready": all(item["execution_ready"] for item in checks),
        "bindings": checks,
    }


def run_combo_execution_parity(case: Mapping[str, Any]) -> dict[str, Any]:
    """Run exact binding audit plus real same-snapshot V1/V2 component parity."""
    binding = audit_combo_bindings(case.get("binding", {}))
    market_snapshot_id = case.get("market_snapshot_id")
    if not isinstance(market_snapshot_id, str) or not market_snapshot_id.strip():
        raise ValueError("combo parity requires a separate frozen market_snapshot_id")
    components = case.get("components")
    if not isinstance(components, Mapping) or set(components) != set(COMPONENT_RUNNERS):
        raise ValueError(
            "combo parity requires selection, buy, sell, risk and execution component cases"
        )
    results = {}
    for name, runner in COMPONENT_RUNNERS.items():
        component_case = components[name]
        if not isinstance(component_case, Mapping):
            raise ValueError(f"{name} parity case must be an object")
        if component_case.get("suite_snapshot_id") != binding["snapshot_id"]:
            raise ValueError(f"{name} parity case must bind the exact approved suite snapshot_id")
        if component_case.get("snapshot_id") != market_snapshot_id:
            raise ValueError(f"{name} parity case must use the same market_snapshot_id")
        results[name] = runner(component_case)
    statuses = {item.get("status") for item in results.values()}
    overall = (
        "parity" if statuses == {"parity"} and binding["status"] == "parity"
        and binding["execution_ready"] else
        "execution_error" if "execution_error" in statuses else
        "diverged" if "diverged" in statuses else "not_proven"
    )
    fingerprint_payload = {
        "suite_snapshot_id": binding["snapshot_id"],
        "market_snapshot_id": market_snapshot_id,
        "source_digest": binding["source_digest"],
        "component_input_hashes": {
            name: result.get("input_sha256") for name, result in results.items()
        },
    }
    fingerprint = hashlib.sha256(json.dumps(
        fingerprint_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    return {
        "domain": "combo",
        "status": overall,
        "accepted": overall == "parity",
        "same_snapshot_binding": True,
        "same_market_snapshot": True,
        "suite_snapshot_id": binding["snapshot_id"],
        "market_snapshot_id": market_snapshot_id,
        "binding_audit": binding,
        "components": results,
        "summary": {
            "total": len(COMPONENT_RUNNERS),
            "parity": sum(item.get("status") == "parity" for item in results.values()),
            "diverged": sum(item.get("status") == "diverged" for item in results.values()),
            "execution_error": sum(item.get("status") == "execution_error" for item in results.values()),
            "not_proven": sum(item.get("status") not in {"parity", "diverged", "execution_error"}
                              for item in results.values()),
        },
        "input_fingerprint": fingerprint,
        "acceptance_scope": "exact_four_version_binding_and_five_domain_decision_parity",
        "paper_ledger_lifecycle_parity_claimed": False,
    }


__all__ = ["load_combo_binding_case", "audit_combo_bindings", "run_combo_execution_parity"]
