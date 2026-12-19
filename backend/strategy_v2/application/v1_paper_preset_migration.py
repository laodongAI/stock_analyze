"""Migration of in-code paper presets with semantic deduplication against V1 fusion history."""
from __future__ import annotations

import json
from contextlib import closing
from typing import Any

from stock_analysis.paper_strategy_presets import PRESETS
from backend.strategy_v2.infrastructure.v1_source_database import open_v1_source_readonly
from backend.strategy_v2.application.v1_fusion_migration import (
    KINDS, MIGRATION_FEATURE, MigrationManifest, _contracts, _find_asset,
)
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.domain.strategy_contracts import validate_native_contract
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository, content_hash,
)
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


FAMILY = "paper_strategy_presets"


def _semantic_payload(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "strategy_id": str(item.get("strategy_id") or ""),
        "name": str(item.get("name") or ""),
        "description": str(item.get("description") or ""),
        "config": item.get("config") or {},
        "execution": item.get("execution") or {},
    }


def _fusion_semantic_matches(preset: dict[str, Any]) -> list[dict[str, Any]]:
    with closing(open_v1_source_readonly()) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fusion_strategy_version'"
        ).fetchone()
        if not exists:
            return []
        rows = conn.execute("""SELECT strategy_id,version,name,description,config_json,execution_json
            FROM fusion_strategy_version ORDER BY strategy_id,version""").fetchall()
    expected = _semantic_payload(preset)
    matches = []
    for row in rows:
        try:
            candidate = {
                "strategy_id": str(row[0]), "version": int(row[1]),
                "name": str(row[2] or ""), "description": str(row[3] or ""),
                "config": json.loads(row[4] or "{}"),
                "execution": json.loads(row[5] or "{}"),
            }
        except (TypeError, ValueError):
            continue
        if _semantic_payload(candidate) == expected:
            matches.append(candidate)
    return matches


def import_paper_strategy_presets_native(
    strategy_repository: SQLiteStrategyRepository | None = None,
    suite_repository: SQLiteSuiteRepository | None = None,
    *, manifest: MigrationManifest | None = None,
) -> dict[str, Any]:
    strategies = strategy_repository or SQLiteStrategyRepository()
    suites = suite_repository or SQLiteSuiteRepository(strategies.database_path)
    ledger = manifest or MigrationManifest(strategies.database_path)
    validation = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(
        {"type": "feature", "key": MIGRATION_FEATURE}
    )
    if not validation.valid:
        raise RuntimeError("reserved migration feature is unavailable")

    results = []
    for preset in PRESETS:
        source = _semantic_payload(preset)
        source["version"] = 1
        source["source_snapshot"] = json.loads(json.dumps(preset, ensure_ascii=False, sort_keys=True))
        digest = content_hash(source)
        source_id = source["strategy_id"]
        prior = ledger.get(FAMILY, source_id, 1)
        if prior and prior["source_digest"] != digest:
            raise RuntimeError(f"paper preset source digest conflict: {source_id}@v1")

        matches = _fusion_semantic_matches(preset)
        if matches:
            if len(matches) != 1:
                raise RuntimeError(
                    f"ambiguous materialized preset match: {source_id}; "
                    f"matched {len(matches)} fusion versions"
                )
            match = matches[0]
            fusion_manifest = ledger.get(
                "fusion_strategy_version", match["strategy_id"], match["version"]
            )
            if fusion_manifest is None or not fusion_manifest["targets"].get("suite_id"):
                raise RuntimeError(
                    f"fusion source must be migrated before preset alias: "
                    f"{match['strategy_id']}@v{match['version']}"
                )
            alias_targets = {
                "alias_of": {
                    "source_family": "fusion_strategy_version",
                    "source_id": match["strategy_id"], "source_version": match["version"],
                },
                "assets": fusion_manifest["targets"].get("assets", {}),
                "suite_id": fusion_manifest["targets"]["suite_id"],
                "suite_version": fusion_manifest["targets"]["suite_version"],
                "suite_hash": fusion_manifest["targets"].get("suite_hash"),
                "research_snapshot_id": fusion_manifest["targets"].get("research_snapshot_id"),
            }
            ledger.put(FAMILY, source_id, 1, digest, alias_targets,
                       "deduplicated_alias",
                       {"matched_semantic_fields": [
                           "strategy_id", "name", "description", "config", "execution"
                       ], "parity": "inherited_not_proven"})
            results.append({
                "strategy_id": source_id, "version": 1,
                "status": "deduplicated_alias", "targets": alias_targets,
                "execution_enabled": False,
            })
            continue

        contracts = _contracts(source, digest, FAMILY)
        refs = {}
        created_count = 0
        for kind in KINDS:
            migration_key = f"{FAMILY}:{source_id}@v1:{kind}"
            contract = contracts[kind]
            validate_native_contract(kind, contract)
            metadata = {
                "migration_key": migration_key,
                "migration_status": "blocked_until_native_evaluator",
                "native_contract": contract,
                "source_exact_snapshot": source,
                "source_digest": digest,
            }
            expression = {"type": "feature", "key": MIGRATION_FEATURE}
            existing = _find_asset(strategies, migration_key)
            if existing:
                if existing["metadata"] != metadata or existing["expression"] != expression:
                    raise RuntimeError(f"paper preset target conflict: {migration_key}")
                version_record = existing
            else:
                version_record = strategies.create_asset(
                    name=f"{source['name']} · V2 {kind}",
                    strategy_type=kind, expression=expression,
                    validation=validation.as_dict(),
                    description=f"V1纸面预设 {source_id}@v1 迁移；仅供研究。",
                    metadata=metadata,
                )
                created_count += 1
            refs[kind] = {
                "asset_id": version_record["asset_id"],
                "version": version_record["version"],
                "content_hash": version_record["content_hash"],
            }

        suite_name = f"V1纸面预设迁移 · {source_id} · v1"
        suite_version = None
        prior_suite_id = (prior or {}).get("targets", {}).get("suite_id")
        prior_suite_version = (prior or {}).get("targets", {}).get("suite_version")
        if prior_suite_id and prior_suite_version:
            try:
                suite_version = suites.get_version(prior_suite_id, int(prior_suite_version))
            except Exception:
                suite_version = None
        if suite_version is None:
            found = suites.find_suite_by_name(suite_name)
            if found:
                suite_version = suites.get_version(found["suite_id"], int(found["latest_version"]))
                if suite_version["bindings"] != refs:
                    raise RuntimeError(f"paper preset suite binding conflict: {source_id}")
            else:
                suite_version = suites.create_suite(suite_name, refs)
        elif suite_version["bindings"] != refs:
            raise RuntimeError(f"paper preset suite binding conflict: {source_id}")

        snapshot = suites.create_research_snapshot(
            suite_version["suite_id"], int(suite_version["version"])
        )
        targets = {
            "assets": refs, "suite_id": suite_version["suite_id"],
            "suite_version": suite_version["version"],
            "suite_hash": suite_version["content_hash"],
            "research_snapshot_id": snapshot["snapshot_id"],
        }
        ledger.put(FAMILY, source_id, 1, digest, targets, "imported_blocked", {
            "kind_status": {kind: contracts[kind]["migration_class"] for kind in KINDS},
            "created_asset_count": created_count, "parity": "not_proven",
        })
        results.append({
            "strategy_id": source_id, "version": 1,
            "status": "imported_blocked", "targets": targets,
            "created_asset_count": created_count, "execution_enabled": False,
        })

    return {
        "source_count": len(PRESETS),
        "imported_count": sum(x["status"] == "imported_blocked" for x in results),
        "deduplicated_count": sum(x["status"] == "deduplicated_alias" for x in results),
        "excluded_count": 0, "results": results,
        "execution_enabled": False, "acceptance": False,
    }
