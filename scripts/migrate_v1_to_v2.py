"""Run the guarded, repeatable V1 -> V2 strategy migration and write a report.

The V1 database is opened read-only. The V2 database is backed up before any
migration write. Imported legacy trading/history records remain execution
blocked until semantic and V1/V2 parity acceptance is completed.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPOSITORY_ROOT / "backend"
for candidate in (REPOSITORY_ROOT, BACKEND_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))


def _resolved_distinct_paths(v1_path: str | Path, v2_path: str | Path) -> tuple[Path, Path]:
    v1 = Path(v1_path).expanduser().resolve()
    v2 = Path(v2_path).expanduser().resolve()
    if v1 == v2:
        raise ValueError("V1 and V2 must remain separate database files")
    if not v1.is_file():
        raise FileNotFoundError(f"V1 database does not exist: {v1}")
    if not v2.is_file():
        raise FileNotFoundError(f"V2 database does not exist: {v2}")
    return v1, v2



def _validate_report_path(output_path: str | Path, v1_path: str | Path, v2_path: str | Path) -> Path:
    output = Path(output_path).expanduser().resolve()
    v1 = Path(v1_path).expanduser().resolve()
    v2 = Path(v2_path).expanduser().resolve()
    if output in {v1, v2}:
        raise ValueError("report output path must not overwrite either database")
    return output



def _validate_backup_path(backup_path: str | Path, v1_path: str | Path,
                          v2_path: str | Path, report_path: str | Path) -> Path:
    backup = Path(backup_path).expanduser().resolve()
    protected = {
        Path(v1_path).expanduser().resolve(),
        Path(v2_path).expanduser().resolve(),
        Path(report_path).expanduser().resolve(),
    }
    if backup in protected:
        raise ValueError("backup path must differ from both databases and the report path")
    return backup


def _integrity_check(path: Path) -> list[str]:
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30.0)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA cache_size=-131072")
        return [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]



def _foreign_key_violations(path: Path) -> list[dict[str, Any]]:
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30.0)) as connection:
        connection.execute("PRAGMA query_only=ON")
        return [
            {"table": str(row[0]), "rowid": row[1], "parent": str(row[2]), "fkid": int(row[3])}
            for row in connection.execute("PRAGMA foreign_key_check")
        ]


def _backup_database(database_path: Path, backup_path: Path) -> dict[str, Any]:
    """Create a consistent SQLite online backup; never overwrite a prior backup."""
    database_path = database_path.resolve()
    backup_path = backup_path.resolve()
    if database_path == backup_path:
        raise ValueError("backup path must differ from the V2 database path")
    if backup_path.exists():
        raise FileExistsError(f"refusing to overwrite existing backup: {backup_path}")
    backup_path.parent.mkdir(parents=True, exist_ok=True)

    source_uri = database_path.as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(source_uri, uri=True, timeout=30.0)) as source:
            source.execute("PRAGMA query_only=ON")
            with closing(sqlite3.connect(str(backup_path), timeout=30.0)) as destination:
                source.backup(destination)
                destination.commit()
        integrity = _integrity_check(backup_path)
        foreign_keys = _foreign_key_violations(backup_path)
        if integrity != ["ok"] or foreign_keys:
            backup_path.unlink(missing_ok=True)
            raise RuntimeError(
                f"V2 backup checks failed: integrity={integrity}, foreign_keys={foreign_keys}"
            )
    except Exception:
        if backup_path.exists():
            backup_path.unlink()
        raise

    return {
        "path": str(backup_path),
        "size_bytes": backup_path.stat().st_size,
        "integrity_check": integrity,
        "foreign_key_violations": foreign_keys,
        "verified": True,
    }


def _source_summary(inventory: dict[str, Any]) -> dict[str, Any]:
    source = inventory["source_inventory"]
    history = source.get("history_and_references", {})
    return {
        "source_record_total": source.get("source_record_total", 0),
        "strategy_families": {
            "fusion_strategy_version": source.get("fusion_strategy_version", {}).get("record_count", 0),
            "paper_strategy_presets": source.get("paper_strategy_presets", {}).get("record_count", 0),
            "strategy_lab_trade": source.get("strategy_lab", {}).get("trade_count", 0),
            "strategy_lab_event": source.get("strategy_lab", {}).get("event_count", 0),
            "strategy_set_store": source.get("strategy_set_store", {}).get("record_count", 0),
            "strategy_set_builtin_presets": source.get("strategy_set_store", {}).get("builtin_preset_count", 0),
            "legacy_typed_versions": source.get("legacy_typed_strategy", {}).get("version_count", 0),
        },
        "historical_table_counts": history.get("table_counts", {}),
        "invalid_history_json_count": history.get("invalid_json_field_count", 0),
        "orphan_typed_definition_count": source.get("legacy_typed_strategy", {}).get("orphan_definition_count", 0),
    }


def _migration_data_acceptance(reconciliation: dict[str, Any], integrity_ok: bool) -> bool:
    """Accept archived data only when source, archive and explicit links reconcile."""
    return bool(
        reconciliation.get("all_sources_accounted")
        and reconciliation.get("history_count_reconciled")
        and reconciliation.get("history_archive_verified")
        and reconciliation.get("all_historical_links_resolved")
        and integrity_ok
    )


def _validate_versioned_manifest(path: str | Path, v1_path: Path, v2_path: Path, source_inventory: dict[str, Any]) -> dict[str, Any]:
    """Require the reviewed versioned export to describe this exact V1 snapshot."""
    from backend.strategy_v2.application.serialization import content_hash

    manifest_path = Path(path).expanduser().resolve()
    package = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if package.get("manifest_schema_version") != 1 or package.get("manifest_kind") != "v1_strategy_migration_inventory":
        raise ValueError("unsupported V1 migration manifest schema or kind")
    declared_source = Path(package.get("source_database", {}).get("path", "")).expanduser().resolve()
    if declared_source != v1_path.resolve():
        raise ValueError("migration manifest belongs to a different V1 database path")
    declared_target = Path(package.get("target_database", {}).get("path", "")).expanduser().resolve()
    if declared_target != v2_path.resolve() or package.get("target_database", {}).get("must_remain_separate") is not True:
        raise ValueError("migration manifest belongs to a different V2 target or violates database separation")
    expected = str(package.get("source_inventory_sha256") or "")
    actual = content_hash(source_inventory)
    if len(expected) != 64 or expected != actual:
        raise ValueError(
            "V1 source inventory changed after manifest export; regenerate and review the versioned manifest"
        )
    if package.get("acceptance", {}).get("execution_enabled") is not False:
        raise ValueError("migration manifest must keep execution disabled")
    return {
        "path": str(manifest_path),
        "source_inventory_sha256": actual,
        "strategy_family_counts": package.get("source_summary", {}),
        "verified_against_current_source": True,
    }


def _write_report(report: dict[str, Any], output: Path | None) -> None:
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n"
    if output is not None:
        output = output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(output.name + ".tmp")
        temporary.write_text(rendered, encoding="utf-8")
        temporary.replace(output)
    print(rendered)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Back up V2, migrate V1 strategy/history evidence, and write a verification report."
    )
    parser.add_argument("--v1-db", required=True, help="Existing V1 data_cache/store.db")
    parser.add_argument("--v2-db", required=True, help="Existing isolated V2 data_cache/strategy_v2.db")
    parser.add_argument("--output", required=True, help="JSON migration report path")
    parser.add_argument("--manifest-file", help="Reviewed versioned JSON from export_v1_strategy_migration_manifest.py; required for writes")
    parser.add_argument("--backup", help="Optional V2 backup path; default is a timestamped sibling file")
    parser.add_argument("--dry-run", action="store_true", help="Inventory only; do not write to V2")
    args = parser.parse_args(argv)

    started = datetime.now(timezone.utc)
    report: dict[str, Any] = {
        "report_schema_version": 1,
        "operation": "v1_to_v2_strategy_migration",
        "read_only_source": True,
        "execution_enabled": False,
        "started_at": started.isoformat(),
        "status": "running",
    }
    output = _validate_report_path(args.output, args.v1_db, args.v2_db)
    try:
        v1_path, v2_path = _resolved_distinct_paths(args.v1_db, args.v2_db)
        report["databases"] = {"v1_source": str(v1_path), "v2_target": str(v2_path)}
        report["source_integrity_before"] = _integrity_check(v1_path)
        report["target_integrity_before"] = _integrity_check(v2_path)
        report["source_foreign_key_violations_before"] = _foreign_key_violations(v1_path)
        report["target_foreign_key_violations_before"] = _foreign_key_violations(v2_path)
        if (
            report["source_integrity_before"] != ["ok"]
            or report["target_integrity_before"] != ["ok"]
            or report["source_foreign_key_violations_before"]
            or report["target_foreign_key_violations_before"]
        ):
            raise RuntimeError("database integrity/foreign-key check failed; migration was not started")

        # The migration adapters resolve the V1 source through the legacy store
        # module. Point that read-only source seam at the explicitly supplied DB.
        from stock_analysis import store
        store.DB_PATH = str(v1_path)

        from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory
        before = audit_v1_strategy_inventory(target_database_path=str(v2_path))
        report["source_inventory_before"] = _source_summary(before)
        if args.manifest_file:
            report["versioned_source_manifest"] = _validate_versioned_manifest(
                args.manifest_file, v1_path, v2_path, before["source_inventory"],
            )
        elif not args.dry_run:
            raise ValueError(
                "--manifest-file is required for any V2 migration write; export and review the versioned manifest first"
            )

        if args.dry_run:
            report["status"] = "dry_run_complete"
            report["migration_performed"] = False
            report["target_inventory_before"] = before.get("v2_target_inventory", {})
            report["acceptance"] = {
                "source_inventory_generated": True,
                "versioned_manifest_verified": bool(args.manifest_file),
                "migration_verified": False,
                "reason": "Dry-run mode does not write to the V2 database.",
            }
            return_code = 0
        else:
            stamp = started.strftime("%Y%m%dT%H%M%SZ")
            requested_backup = (
                Path(args.backup).expanduser()
                if args.backup
                else v2_path.with_name(f"{v2_path.name}.pre-v1-migration-{stamp}.bak")
            )
            backup_path = _validate_backup_path(requested_backup, v1_path, v2_path, output)
            report["v2_backup"] = _backup_database(v2_path, backup_path)

            from backend.strategy_v2.application.v1_migration_runner import run_v1_migration_batch
            migration = run_v1_migration_batch(str(v2_path))
            report["migration_result"] = migration

            after = audit_v1_strategy_inventory(target_database_path=str(v2_path))
            report["source_inventory_after"] = _source_summary(after)
            report["target_inventory_after"] = after.get("v2_target_inventory", {})
            report["source_integrity_after"] = _integrity_check(v1_path)
            report["target_integrity_after"] = _integrity_check(v2_path)
            report["source_foreign_key_violations_after"] = _foreign_key_violations(v1_path)
            report["target_foreign_key_violations_after"] = _foreign_key_violations(v2_path)

            reconciliation = migration.get("reconciliation", {})
            source_accounted = bool(reconciliation.get("all_sources_accounted"))
            history_accounted = bool(reconciliation.get("history_count_reconciled"))
            history_links_resolved = bool(reconciliation.get("all_historical_links_resolved"))
            integrity_ok = (
                report["source_integrity_after"] == ["ok"]
                and report["target_integrity_after"] == ["ok"]
                and not report["source_foreign_key_violations_after"]
                and not report["target_foreign_key_violations_after"]
            )
            report["acceptance"] = {
                "source_records_accounted": source_accounted,
                "historical_records_archived_and_manifested": history_accounted,
                "historical_archive_integrity_verified": bool(
                    reconciliation.get("history_archive_verified")
                ),
                "historical_strategy_links_resolved": history_links_resolved,
                "historical_relationships_resolved": bool(
                    reconciliation.get("all_historical_relationships_resolved")
                ),
                "both_databases_integrity_ok": integrity_ok,
                "semantic_equivalence_proven": False,
                "v1_v2_execution_parity_proven": False,
                "execution_enabled": False,
                "migration_data_acceptance": _migration_data_acceptance(reconciliation, integrity_ok),
                "full_product_acceptance": False,
            }
            report["status"] = (
                "migration_recorded_full_acceptance_pending"
                if report["acceptance"]["migration_data_acceptance"]
                else "migration_incomplete_review_required"
            )
            # Exit 2 means migration ran, but semantic/parity acceptance remains
            # deliberately blocked. Exit 0 is reserved for a later full gate.
            return_code = 2
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        return_code = 3

    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    report["exit_code"] = return_code
    _write_report(report, output)
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
