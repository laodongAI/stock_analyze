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
from backend.strategy_v2.application.v1_typed_strategy_migration import (
    import_v1_typed_strategy_versions_native,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository



def _reconcile_strategy_sources(source: dict[str, Any], manifest) -> dict[str, Any]:
    """Require both a manifest row and an exact source digest for every V1 definition."""
    families = (
        ("fusion_strategy_version", "records"),
        ("paper_strategy_presets", "records"),
        ("strategy_lab", "records"),
        ("strategy_set_store", "records"),
        ("strategy_set_presets", "builtin_presets"),
        ("legacy_typed_strategy", "records"),
    )
    # Exported inventories nest presets under the store. Older manifests
    # expose a separate strategy_set_presets family.
    groups = dict(source)
    groups.setdefault("strategy_set_presets", source["strategy_set_store"])
    expected = [
        (family, str(item["strategy_id"]), int(item["version"]), str(item["source_digest"]))
        for family, field in families
        for item in groups[family][field]
    ]
    statuses, missing, mismatches = [], [], []
    for family, source_id, version, digest in expected:
        entry = manifest.get(family, source_id, version)
        identity = {
            "source_family": family,
            "source_id": source_id,
            "source_version": version,
        }
        if entry is None:
            missing.append(identity)
            continue
        if str(entry.get("source_digest") or "") != digest:
            mismatches.append({
                **identity,
                "expected_source_digest": digest,
                "manifest_source_digest": entry.get("source_digest"),
            })
            continue
        statuses.append({
            **identity, "status": entry["status"], "source_digest": digest,
        })
    return {
        "expected": len(expected), "manifested": len(statuses),
        "missing": missing, "digest_mismatches": mismatches,
        "statuses": statuses,
    }

def _reconcile_historical_links(history: dict[str, Any]) -> dict[str, Any]:
    """Expose every unresolved strategy-version binding instead of hiding it in archive counts."""
    linked, archived_only, unresolved, unbound, invalid_json, invalid_strategy_refs = [], [], [], [], [], []
    linked_relationships, unresolved_relationships = [], []
    by_table: dict[str, dict[str, int]] = {}
    for record in history.get("results", []):
        table = str(record["source_table"])
        counts = by_table.setdefault(table, {
            "records": 0, "linked": 0, "archived_only_linked": 0, "unresolved": 0, "unbound": 0,
            "invalid_json_reference_fields": 0,
            "invalid_strategy_reference_fields": 0,
        })
        counts["records"] += 1
        malformed_fields = list(record.get("invalid_json_reference_fields", []))
        malformed_strategy_fields = list(record.get("invalid_strategy_reference_fields", []))
        if malformed_strategy_fields:
            counts["invalid_strategy_reference_fields"] += len(malformed_strategy_fields)
            invalid_strategy_refs.append({
                "source_table": table,
                "source_key": record["source_key"],
                "columns": malformed_strategy_fields,
            })
        if malformed_fields:
            invalid_json.append({
                "source_table": table,
                "source_key": record["source_key"],
                "columns": malformed_fields,
            })
            counts["invalid_json_reference_fields"] += len(malformed_fields)
        for relationship in record.get("history_relationships", []):
            detail = {
                "source_table": table,
                "source_key": record["source_key"],
                **dict(relationship),
            }
            if relationship.get("status") == "linked":
                linked_relationships.append(detail)
            else:
                unresolved_relationships.append(detail)
        for link in record.get("strategy_links", []):
            status = str(link.get("status") or "")
            detail = {
                "source_table": table,
                "source_key": record["source_key"],
                "role": link.get("role"),
                "strategy_id": link.get("strategy_id"),
                "version": link.get("version"),
                "source_family": link.get("source_family"),
                "status": status,
            }
            if status == "linked":
                linked.append(detail)
                counts["linked"] += 1
            elif status == "archived_only_linked":
                archived_only.append(detail)
                counts["archived_only_linked"] += 1
            elif status == "unresolved_source_version":
                unresolved.append(detail)
                counts["unresolved"] += 1
            elif status == "archived_unbound":
                unbound.append(detail)
                counts["unbound"] += 1
    return {
        "linked_reference_count": len(linked) + len(archived_only),
        "native_linked_reference_count": len(linked),
        "archived_only_reference_count": len(archived_only),
        "archived_only_references": archived_only,
        "unresolved_reference_count": len(unresolved),
        "unbound_record_count": len(unbound),
        "invalid_json_reference_field_count": sum(
            len(item["columns"]) for item in invalid_json
        ),
        "invalid_strategy_reference_field_count": sum(
            len(item["columns"]) for item in invalid_strategy_refs
        ),
        "invalid_strategy_reference_fields": invalid_strategy_refs,
        "invalid_json_reference_fields": invalid_json,
        "linked_history_relationship_count": len(linked_relationships),
        "unresolved_history_relationship_count": len(unresolved_relationships),
        "unresolved_history_relationships": unresolved_relationships,
        "all_historical_relationships_resolved": not unresolved_relationships,
        "by_source_table": by_table,
        "unresolved_references": unresolved,
        "all_explicit_references_linked": (
            not unresolved and not invalid_json and not invalid_strategy_refs
        ),
    }


def run_v1_migration_batch(
    database_path: str | None = None,
) -> dict[str, Any]:
    """Run source families in dependency order and reconcile every source manifest."""
    strategies = SQLiteStrategyRepository(database_path)
    suites = SQLiteSuiteRepository(strategies.database_path)
    manifest = MigrationManifest(strategies.database_path)

    before = audit_v1_strategy_inventory(target_database_path=strategies.database_path)
    source = before["source_inventory"]

    # Ordering is intentional: paper presets may alias fusion versions; typed
    # V1 assets must be manifested before history links resolve exact source versions.
    fusion = import_v1_fusion_versions_native(strategies, suites, manifest=manifest)
    paper = import_paper_strategy_presets_native(strategies, suites, manifest=manifest)
    strategy_sets = import_v1_presets_native(
        strategies, suites, include_saved_versions=True, manifest=manifest,
    )
    strategy_lab = import_strategy_lab_research_native(
        strategies.database_path, manifest=manifest,
    )
    typed_strategies = import_v1_typed_strategy_versions_native(strategies.database_path)
    history = import_v1_historical_records(strategies.database_path, manifest=manifest)
    after = audit_v1_strategy_inventory(target_database_path=strategies.database_path)

    strategy_reconciliation = _reconcile_strategy_sources(source, manifest)
    manifest_statuses = strategy_reconciliation["statuses"]
    missing = strategy_reconciliation["missing"]
    digest_mismatches = strategy_reconciliation["digest_mismatches"]

    history_expected = sum(history["table_counts"].values())
    history_missing_records = []
    history_digest_mismatches = []
    history_manifest_count = 0
    for item in history["results"]:
        family = f"history:{item['source_table']}"
        source_id = hashlib.sha256(
            f"{item['source_table']}|{item['source_key']}".encode("utf-8")
        ).hexdigest()
        entry = manifest.get(family, source_id, 1)
        identity = {
            "source_table": item["source_table"],
            "source_key": item["source_key"],
        }
        if entry is None:
            history_missing_records.append(identity)
        elif str(entry.get("source_digest") or "") != str(item["source_digest"]):
            history_digest_mismatches.append({
                **identity,
                "expected_source_digest": item["source_digest"],
                "manifest_source_digest": entry.get("source_digest"),
            })
        else:
            history_manifest_count += 1
    history_missing = len(history_missing_records)
    history_link_reconciliation = _reconcile_historical_links(history)
    target_history = after["v2_target_inventory"]["native_strategy_v2"]
    target_history_integrity = {
        "record_count": int(target_history.get("history_record_count", 0)),
        "link_count": int(target_history.get("history_link_count", 0)),
        "edge_count": int(target_history.get("history_edge_count", 0)),
        "digest_mismatch_count": int(
            target_history.get("history_record_digest_mismatch_count", 0)
        ),
        "orphan_link_count": int(target_history.get("orphan_history_link_count", 0)),
        "orphan_edge_count": int(target_history.get("orphan_history_edge_count", 0)),
        "invalid_json_field_count": int(
            target_history.get("invalid_history_json_field_count", 0)
        ),
    }
    history_archive_verified = (
        target_history_integrity["record_count"] == history_expected
        and target_history_integrity["digest_mismatch_count"] == 0
        and target_history_integrity["orphan_link_count"] == 0
        and target_history_integrity["orphan_edge_count"] == 0
        and target_history_integrity["invalid_json_field_count"] == 0
    )
    all_historical_links_resolved = (
        history_link_reconciliation["all_explicit_references_linked"]
        and not history_link_reconciliation["archived_only_reference_count"]
        and history_link_reconciliation["all_historical_relationships_resolved"]
        and int(target_history.get("unresolved_history_link_count", 0)) == 0
        and target_history_integrity["orphan_link_count"] == 0
        and target_history_integrity["orphan_edge_count"] == 0
    )
    excluded = sum(
        item["status"].startswith("excluded_") for item in manifest_statuses
    )
    aliases = sum(item["status"] == "deduplicated_alias" for item in manifest_statuses)
    imported = sum(item["status"] == "imported_blocked" for item in manifest_statuses)
    archived_only = sum(item["status"] == "archived_only_blocked" for item in manifest_statuses)
    # Unsupported V1 kinds are deliberately preserved as immutable archive-only
    # records. Inventory coverage alone cannot pass native migration acceptance.
    accounted_statuses = imported + aliases + excluded
    unaccounted_statuses = [
        item for item in manifest_statuses
        if item["status"] not in {"imported_blocked", "deduplicated_alias"}
        and not item["status"].startswith("excluded_")
    ]
    all_accounted = (
        not missing and not digest_mismatches
        and not history_missing_records and not history_digest_mismatches
        and history_manifest_count == history_expected
        and len(history["results"]) == history_expected
        and not unaccounted_statuses
        and accounted_statuses == strategy_reconciliation["expected"]
        and int(source.get("legacy_typed_strategy", {}).get("orphan_definition_count", 0)) == 0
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
            "legacy_typed_strategy_versions": typed_strategies,
            "historical_records": history,
        },
        "reconciliation": {
            "expected_strategy_sources": strategy_reconciliation["expected"],
            "manifested_strategy_sources": len(manifest_statuses),
            "history_expected": history_expected,
            "history_manifested": history_manifest_count,
            "history_result_count": len(history["results"]),
            "history_count_reconciled": (
                history_manifest_count == history_expected
                and len(history["results"]) == history_expected
                and target_history_integrity["record_count"] == history_expected
            ),
            "history_archive_integrity": target_history_integrity,
            "history_archive_verified": history_archive_verified,
            "imported_blocked": imported,
            "deduplicated_alias": aliases,
            "archived_only_blocked": archived_only,
            "excluded": excluded,
            "unaccounted_strategy_statuses": unaccounted_statuses,
            "orphan_typed_strategy_definitions": int(source.get("legacy_typed_strategy", {}).get("orphan_definition_count", 0)),
            "missing_strategy_sources": missing,
            "strategy_source_digest_mismatches": digest_mismatches,
            "missing_history_records": history_missing,
            "missing_history_record_details": history_missing_records,
            "history_source_digest_mismatches": history_digest_mismatches,
            "historical_link_reconciliation": history_link_reconciliation,
            "all_sources_accounted": all_accounted,
            "all_historical_links_resolved": all_historical_links_resolved,
            "all_historical_relationships_resolved": history_link_reconciliation[
                "all_historical_relationships_resolved"
            ],
            "historical_links_acceptance": (
                "resolved" if all_historical_links_resolved else "blocked_unresolved_references"
            ),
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
