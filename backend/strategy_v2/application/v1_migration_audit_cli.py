"""Command-line entry point for read-only V1/V2 migration inventory audits."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only per-source V1 migration, V2 orphan and history-link audit."
    )
    parser.add_argument(
        "--target-db", default=None,
        help="V2 strategy database path; defaults to the configured strategy_v2 database.",
    )
    parser.add_argument(
        "--output", default=None,
        help="Optional JSON report path. The report is also printed to stdout.",
    )
    parser.add_argument(
        "--strict", action="store_true",
        help="Exit with status 2 when source gaps, V2 orphans, unresolved history links, "
             "or malformed source, manifest, metadata or archived JSON are found.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = audit_v1_strategy_inventory(target_database_path=args.target_db)
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)

    if not args.strict:
        return 0
    source_inventory = report.get("source_inventory", {})
    source_status = source_inventory.get("source_migration_status", {})
    source_gaps = any(
        item.get("missing_count", 0)
        or item.get("digest_mismatch_count", 0)
        or item.get("excluded_count", 0)
        or item.get("unknown_status_count", 0)
        or item.get("invalid_alias_count", 0)
        or item.get("unaccounted_count", 0)
        or item.get("unexpected_manifest_record_count", 0)
        for item in source_status.values()
    )
    source_parse_gaps = any(
        record.get("parse_status") == "invalid_json"
        for family in (
            "strategy_set_store", "fusion_strategy_version",
            "paper_strategy_presets", "strategy_lab",
        )
        for record in source_inventory.get(family, {}).get("records", [])
    )
    target = report.get("v2_target_inventory", {}).get("native_strategy_v2", {})
    source_history = report.get("source_inventory", {}).get("history_and_references", {})
    history_gaps = bool(
        target.get("unresolved_history_link_count", 0)
        or target.get("invalid_history_json_field_count", 0)
        or target.get("invalid_manifest_json_count", 0)
        or target.get("invalid_strategy_metadata_json_count", 0)
        or target.get("manifest_target_metadata_mismatch_count", 0)
        or target.get("duplicate_migration_key_count", 0)
        or source_history.get("invalid_json_field_count", 0)
    )
    orphan_gaps = bool(
        target.get("orphan_native_migration_version_count", 0)
        or target.get("missing_manifest_target_version_count", 0)
    )
    return 2 if source_gaps or source_parse_gaps or history_gaps or orphan_gaps else 0


if __name__ == "__main__":
    raise SystemExit(main())
