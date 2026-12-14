"""Ordered V1 -> V2 migration batch with per-source reconciliation; never enables execution."""
from __future__ import annotations

import hashlib
from typing import Any

from backend.strategy_v2.application.v1_fusion_migration import (
    MigrationManifest, import_v1_fusion_versions_native,
)
from backend.strategy_v2.application.v1_paper_preset_migration import (
    import_paper_strategy_presets_native,
)
from backend.strategy_v2.application.v1_native_migration import import_v1_presets_native
from backend.strategy_v2.application.v1_strategy_lab_migration import (
    import_strategy_lab_research_native,
)
from backend.strategy_v2.application.v1_historical_reference_migration import (
    import_v1_historical_records,
)
from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


def run_v1_migration_batch(
    database_path: str | None = None,
) -> dict[str, Any]:
    """Run source families in dependency order and reconcile every source manifest."""
    strategies = SQLiteStrategyRepository(database_path)
    suites = SQLiteSuiteRepository(strategies.database_path)
    manifest = MigrationManifest(strategies.database_path)

    before = audit_v1_strategy_inventory(target_database_path=strategies.database_path)
    source = before["source_inventory"]

    # Ordering is intentional: paper presets may alias fusion versions; history
    # records resolve their exact StrategySet/fusion source versions.
    fusion = import_v1_fusion_versions_native(strategies, suites, manifest=manifest)
    paper = import_paper_strategy_presets_native(strategies, suites, manifest=manifest)
    strategy_sets = import_v1_presets_native(
        strategies, suites, include_saved_versions=True, manifest=manifest,
    )
    strategy_lab = import_strategy_lab_research_native(
        strategies.database_path, manifest=manifest,
    )
    history = import_v1_historical_records(strategies.database_path, manifest=manifest)
    after = audit_v1_strategy_inventory(target_database_path=strategies.database_path)

    expected: list[tuple[str, str, int]] = []
    for item in source["fusion_strategy_version"]["records"]:
        expected.append(("fusion_strategy_version", item["strategy_id"], int(item["version"])))
    for item in source["paper_strategy_presets"]["records"]:
        expected.append(("paper_strategy_presets", item["strategy_id"], int(item["version"])))
    for item in source["strategy_lab"]["records"]:
        expected.append(("strategy_lab", item["strategy_id"], int(item["version"])))
    for item in source["strategy_set_store"]["records"]:
        expected.append(("strategy_set_store", item["strategy_id"], int(item["version"])))
    for item in source["strategy_set_store"]["builtin_presets"]:
        expected.append(("strategy_set_presets", item["strategy_id"], int(item["version"])))

    manifest_statuses = []
    missing = []
    for family, source_id, version in expected:
        entry = manifest.get(family, source_id, version)
        if entry is None:
            missing.append({"source_family": family, "source_id": source_id, "source_version": version})
        else:
            manifest_statuses.append({
                "source_family": family, "source_id": source_id, "source_version": version,
                "status": entry["status"], "source_digest": entry["source_digest"],
            })

    history_expected = sum(history["table_counts"].values())
    history_manifest_count = sum(
        1 for item in history["results"]
        if manifest.get(
            f"history:{item['source_table']}",
            hashlib.sha256(
                f"{item['source_table']}|{item['source_key']}".encode("utf-8")
            ).hexdigest(),
            1,
        ) is not None
    )
    history_missing = history_expected - history_manifest_count
    excluded = sum(
        item["status"].startswith("excluded_") for item in manifest_statuses
    )
    aliases = sum(item["status"] == "deduplicated_alias" for item in manifest_statuses)
    imported = sum(item["status"] == "imported_blocked" for item in manifest_statuses)
    all_accounted = not missing and history_missing == 0 and (
        len(manifest_statuses) == len(expected)
    )
    return {
        "source_inventory_before": {
            "strategy_source_count": source["source_record_total"],
            "historical_record_count": history_expected,
        },
        "migration": {
            "fusion_strategy_versions": fusion,
            "paper_strategy_presets": paper,
            "strategy_set_versions_and_presets": strategy_sets,
            "strategy_lab_research": strategy_lab,
            "historical_records": history,
        },
        "reconciliation": {
            "expected_strategy_sources": len(expected),
            "manifested_strategy_sources": len(manifest_statuses),
            "history_expected": history_expected,
            "history_manifested": history_manifest_count,
            "imported_blocked": imported,
            "deduplicated_alias": aliases,
            "excluded": excluded,
            "missing_strategy_sources": missing,
            "missing_history_records": history_missing,
            "all_sources_accounted": all_accounted,
            "manifest_records": manifest_statuses,
        },
        "source_inventory_after": after["source_inventory"],
        "v2_target_inventory_after": after["v2_target_inventory"],
        "execution_enabled": False,
        "parity_status": "not_proven",
        "acceptance": False,
        "acceptance_reason": (
            "Source rows are reconciled only when every manifest is present. "
            "Migration acceptance still requires rule-by-rule semantic review, "
            "historical relationship review and V1/V2 execution parity."
        ),
    }
