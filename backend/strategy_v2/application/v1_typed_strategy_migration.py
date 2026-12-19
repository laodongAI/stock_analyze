"""Import V1 typed strategy versions into native V2 assets without enabling execution.

Only the four native strategy kinds have a direct asset mapping. Legacy trading
strategies stay archived. Explicit four-role combinations become draft suites.
"""
from __future__ import annotations

from collections import defaultdict
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from typing import Any

from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory
from backend.strategy_v2.application.v1_native_migration import MIGRATION_FEATURE
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.v1_migration_repository import MigrationManifest


NATIVE_KINDS = {"selection", "buy", "sell", "risk"}
FAMILY = "legacy_typed_strategy"
MIGRATION_EXPRESSION = {"type": "feature", "key": MIGRATION_FEATURE}


def _find_asset(repository: SQLiteStrategyRepository, migration_asset_key: str):
    offset = 0
    while True:
        page = repository.list_assets(limit=500, offset=offset)
        for asset in page:
            latest = int(asset.get("latest_version") or 0)
            if latest:
                versions = repository.list_versions(asset["asset_id"])
                if any(
                    version["metadata"].get("migration_asset_key") == migration_asset_key
                    for version in versions
                ):
                    return asset
        if len(page) < 500:
            return None
        offset += 500


def _combination_bindings(item, manifest):
    definition = item["snapshot"]["snapshot"]["definition"]
    refs = definition.get("refs")
    roles = {"selection", "buy", "sell", "risk"}
    if not isinstance(refs, dict) or set(refs) != roles:
        return None
    bindings = {}
    for role in sorted(roles):
        ref = refs[role]
        if not isinstance(ref, dict):
            return None
        sid, version = ref.get("strategy_id"), ref.get("version")
        if (not isinstance(sid, str) or not sid or type(version) is not int or version < 1
                or definition.get(role + "_strategy_id", sid) != sid
                or definition.get(role + "_version", version) != version):
            return None
        entry = manifest.get(FAMILY, sid, version)
        if not entry or entry["status"] != "imported_blocked" or entry["detail"].get("source_kind") != role:
            return None
        bindings[role] = entry["targets"]
    return bindings


def _import_combination(item, bindings, suites, manifest):
    sid, version = item["strategy_id"], int(item["version"])
    digest = item["source_digest"]
    prior = manifest.get(FAMILY, sid, version)
    if prior and prior["source_digest"] != digest:
        raise ValueError("combination source digest mismatch")
    name = f"V1 combination / {sid} / v{version} / {digest[:12]}"
    existing = suites.find_suite_by_name(name)
    if prior and prior["status"] == "imported_blocked":
        saved = suites.get_version(prior["targets"]["suite_id"], prior["targets"]["suite_version"])
    elif existing:
        saved = suites.get_version(existing["suite_id"], 1)
    else:
        saved = suites.create_suite(name, bindings)
    if saved["bindings"] != bindings:
        raise ValueError("combination binding conflict")
    targets = {"suite_id": saved["suite_id"], "suite_version": saved["version"], "assets": bindings}
    manifest.put(FAMILY, sid, version, digest, targets, "imported_blocked", {
        "source_kind": "combination", "execution_enabled": False, "parity": "not_proven",
        "equivalence_status": "different", "legacy_snapshot": item["snapshot"],
    })
    return {"strategy_id": sid, "source_version": version, "kind": "combination",
            "status": "imported_blocked", "targets": targets, "execution_enabled": False}


def import_v1_typed_strategy_versions_native(
    database_path: str | None = None,
) -> dict[str, Any]:
    """Migrate supported V1 typed strategy versions; archive-only kinds remain blocked."""
    repository = SQLiteStrategyRepository(database_path)
    manifest = MigrationManifest(repository.database_path)
    inventory = audit_v1_strategy_inventory(target_database_path=repository.database_path)
    records = inventory["source_inventory"]["legacy_typed_strategy"]["records"]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        grouped[str(record["strategy_id"])].append(record)

    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    validation = checker.validate(MIGRATION_EXPRESSION)
    if not validation.valid:
        raise RuntimeError("reserved V1 migration feature is unavailable")

    results = []
    # Resolve combinations only after the individual assets have committed.
    ordered = sorted(grouped.items(), key=lambda pair: (pair[1][0]["kind"] == "combination", pair[0]))
    for strategy_id, versions in ordered:
        versions.sort(key=lambda item: int(item["version"]))
        kinds = {str(item.get("kind") or "unknown") for item in versions}
        kind = next(iter(kinds)) if len(kinds) == 1 else "mixed"
        stable_key = f"{FAMILY}:{strategy_id}"

        invalid_versions = [item for item in versions if item.get("parse_status") != "valid"]
        if invalid_versions:
            for item in versions:
                version = int(item["version"])
                digest = str(item["source_digest"])
                prior = manifest.get(FAMILY, strategy_id, version)
                if prior and prior["source_digest"] != digest:
                    raise RuntimeError(f"V1 typed strategy digest conflict: {strategy_id}@v{version}")
                manifest.put(
                    FAMILY, strategy_id, version, digest, {},
                    "archived_only_blocked",
                    {
                        "source_kind": kind,
                        "equivalence_status": "unsupported",
                        "equivalence_label": "暂不支持",
                        "preservation_status": "raw_history_archived",
                        "reason": "Source snapshot JSON is invalid; preserve raw history without fabricating a native asset.",
                        "execution_enabled": False,
                    },
                )
                results.append({
                    "strategy_id": strategy_id, "source_version": version,
                    "kind": kind, "status": "archived_only_blocked",
                    "equivalence_status": "unsupported", "equivalence_label": "暂不支持",
                    "preservation_status": "raw_history_archived",
                })
            continue

        if kind == "combination":
            bindings = [_combination_bindings(item, manifest) for item in versions]
            if all(bindings):
                suites = SQLiteSuiteRepository(repository.database_path)
                for item, refs in zip(versions, bindings):
                    results.append(_import_combination(item, refs, suites, manifest))
                continue
        if kind not in NATIVE_KINDS:
            for item in versions:
                version = int(item["version"])
                digest = str(item["source_digest"])
                prior = manifest.get(FAMILY, strategy_id, version)
                if prior and prior["source_digest"] != digest:
                    raise RuntimeError(f"V1 typed strategy digest conflict: {strategy_id}@v{version}")
                manifest.put(
                    FAMILY, strategy_id, version, digest, {},
                    "archived_only_blocked",
                    {
                        "source_kind": kind,
                        "equivalence_status": "unsupported",
                        "equivalence_label": "暂不支持",
                        "preservation_status": "raw_history_archived",
                        "reason": (
                            "Legacy trading/combination semantics have no direct one-to-one "
                            "native asset mapping; raw rows and references are archived."
                        ),
                        "execution_enabled": False,
                    },
                )
                results.append({
                    "strategy_id": strategy_id, "source_version": version,
                    "kind": kind, "status": "archived_only_blocked",
                    "equivalence_status": "unsupported", "equivalence_label": "暂不支持",
                    "preservation_status": "raw_history_archived",
                })
            continue

        source_numbers = [int(item["version"]) for item in versions]
        if source_numbers != list(range(1, len(source_numbers) + 1)):
            for item in versions:
                version = int(item["version"])
                digest = str(item["source_digest"])
                manifest.put(
                    FAMILY, strategy_id, version, digest, {},
                    "archived_only_blocked",
                    {
                        "source_kind": kind,
                        "equivalence_status": "unsupported",
                        "equivalence_label": "暂不支持",
                        "preservation_status": "raw_history_archived",
                        "reason": "Source version sequence is not contiguous from v1; automatic native version mapping is unsafe.",
                        "execution_enabled": False,
                    },
                )
                results.append({
                    "strategy_id": strategy_id, "source_version": version,
                    "kind": kind, "status": "archived_only_blocked",
                    "equivalence_status": "unsupported", "equivalence_label": "暂不支持",
                    "preservation_status": "raw_history_archived",
                })
            continue

        asset = _find_asset(repository, stable_key)
        for item in versions:
            source_version = int(item["version"])
            digest = str(item["source_digest"])
            migration_key = f"{stable_key}@v{source_version}"
            prior = manifest.get(FAMILY, strategy_id, source_version)
            if prior and prior["source_digest"] != digest:
                raise RuntimeError(f"V1 typed strategy digest conflict: {strategy_id}@v{source_version}")

            metadata = {
                "migration_key": migration_key,
                "migration_asset_key": stable_key,
                "migration_status": "blocked_until_native_evaluator",
                "source_family": FAMILY,
                "source_strategy_id": strategy_id,
                "source_version": source_version,
                "source_kind": kind,
                "source_digest": digest,
                "equivalence_status": "different",
                "equivalence_label": "存在差异",
                "preservation_status": "native_asset_with_legacy_snapshot",
                "source_lifecycle": item.get("lifecycle"),
                "source_exact_snapshot": item["snapshot"],
                "execution_gate": {
                    "status": "blocked",
                    "reason": "Imported V1 snapshot is preserved; native evaluator and V1/V2 parity are not proven.",
                },
            }

            if prior:
                target = prior["targets"]
                target_version = int(target["version"])
                target_record = repository.get_version(str(target["asset_id"]), target_version)
                if target_record["metadata"] != metadata or target_record["expression"] != MIGRATION_EXPRESSION:
                    raise RuntimeError(f"V1 typed strategy target conflict: {migration_key}")
                asset = repository.get_asset(str(target["asset_id"]))
                saved = target_record
            elif asset is None:
                if source_version != 1:
                    raise RuntimeError(f"missing V1 typed strategy base version: {strategy_id}@v1")
                saved = repository.create_asset(
                    name=str(item.get("name") or strategy_id),
                    strategy_type=kind,
                    description=f"V1 typed strategy {strategy_id} imported as blocked historical version.",
                    expression=MIGRATION_EXPRESSION,
                    validation=validation.as_dict(),
                    metadata=metadata,
                )
                asset = repository.get_asset(saved["asset_id"])
            else:
                existing_versions = repository.list_versions(asset["asset_id"])
                matching = next(
                    (row for row in existing_versions
                     if row["metadata"].get("migration_key") == migration_key),
                    None,
                )
                if matching:
                    if matching["metadata"] != metadata or matching["expression"] != MIGRATION_EXPRESSION:
                        raise RuntimeError(f"V1 typed strategy target conflict: {migration_key}")
                    saved = matching
                else:
                    latest = int(asset.get("latest_version") or 0)
                    if latest != source_version - 1:
                        raise RuntimeError(
                            f"native version sequence conflict for {strategy_id}@v{source_version}: latest={latest}"
                        )
                    saved = repository.create_version(
                        asset["asset_id"], expression=MIGRATION_EXPRESSION,
                        validation=validation.as_dict(), metadata=metadata,
                    )
                    asset = repository.get_asset(asset["asset_id"])

            targets = {
                "asset_id": saved["asset_id"],
                "version": int(saved["version"]),
                "content_hash": saved["content_hash"],
            }
            manifest.put(
                FAMILY, strategy_id, source_version, digest, targets,
                "imported_blocked",
                {
                    "source_kind": kind,
                    "equivalence_status": "different",
                    "equivalence_label": "存在差异",
                    "preservation_status": "native_asset_with_legacy_snapshot",
                    "source_lifecycle": item.get("lifecycle"),
                    "lifecycle_event_count": item.get("lifecycle_event_count", 0),
                    "validation_evidence_count": item.get("validation_evidence_count", 0),
                    "execution_enabled": False,
                    "parity": "not_proven",
                },
            )
            results.append({
                "strategy_id": strategy_id, "source_version": source_version,
                "kind": kind, "status": "imported_blocked", "targets": targets,
                "equivalence_status": "different", "equivalence_label": "存在差异",
                "preservation_status": "native_asset_with_legacy_snapshot",
            })

    return {
        "source_count": len(records),
        "imported_count": sum(item["status"] == "imported_blocked" for item in results),
        "archived_only_blocked_count": sum(
            item["status"] == "archived_only_blocked" for item in results
        ),
        "results": results,
        "execution_enabled": False,
        "parity_status": "not_proven",
        "acceptance": False,
    }
