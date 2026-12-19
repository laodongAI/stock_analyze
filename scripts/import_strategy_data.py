"""CLI for reviewed, idempotent strategy JSON imports."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT, ROOT / "backend"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from backend.strategy_v2.application.strategy_file_import import import_strategy_document
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import versioned strategy assets from a JSON data file.")
    parser.add_argument("--file", required=True, help="Versioned strategy JSON data file")
    parser.add_argument("--v2-db", required=True, help="Existing V2 strategy_v2.db; V1 store.db is never opened")
    parser.add_argument("--dry-run", action="store_true", help="Validate and show the import plan without writes")
    args = parser.parse_args(argv)
    database = Path(args.v2_db).expanduser().resolve()
    if not database.is_file():
        parser.error(f"V2 database does not exist: {database}")
    repository = SQLiteStrategyRepository(str(database), initialize=not args.dry_run)
    try:
        report = import_strategy_document(repository, args.file, dry_run=args.dry_run)
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({
            "status": "failed", "error_type": type(exc).__name__, "error": str(exc),
        }, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
