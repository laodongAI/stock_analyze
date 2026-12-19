from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from backend.strategy_v2.application.rs_native_ledger_mapping import (
    build_rs_native_ledger_mapping_plan,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only audit of RS history compatibility with the V2 native paper ledger."
    )
    parser.add_argument("--v1-db", required=True)
    parser.add_argument("--v2-db", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = Path(args.output)
    for database in (args.v1_db, args.v2_db):
        path = Path(database).resolve(strict=True)
        if output.exists() and output.samefile(path):
            parser.error("report cannot overwrite a database")
        if output.resolve() in [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")]:
            parser.error("report cannot overwrite a SQLite sidecar")
    report = build_rs_native_ledger_mapping_plan(args.v1_db, args.v2_db)
    with open(args.output, "w", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write(chr(10))
    print(json.dumps({
        "native_mapping_ready": report["native_mapping_ready"],
        "fifo_reconstruction": report["fifo_reconstruction"]["status"],
        "writes_performed": False,
        "output": args.output,
    }, ensure_ascii=False))
    return 0 if report["native_mapping_ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
