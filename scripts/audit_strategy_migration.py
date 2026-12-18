from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from backend.strategy_v2.application.migration_reconciliation import audit_strategy_migration_databases


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only audit of separate V1 and V2 strategy SQLite databases."
    )
    parser.add_argument("--v1-db", required=True, help="Path to the existing V1 store.db")
    parser.add_argument("--v2-db", required=True, help="Path to the isolated V2 strategy database")
    parser.add_argument("--output", help="Optional JSON report path")
    args = parser.parse_args()

    report = audit_strategy_migration_databases(args.v1_db, args.v2_db)
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    acceptance = report["acceptance"]
    if not (
        acceptance["v1_integrity_ok"]
        and acceptance["v2_integrity_ok"]
        and acceptance["foreign_keys_clean"]
        and acceptance["duplicate_source_references_absent"]
    ):
        return 3
    if not (
        acceptance["source_to_target_mapping_proven"]
        and acceptance["static_source_ids_mapped"]
        and acceptance["historical_references_proven"]
    ):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
