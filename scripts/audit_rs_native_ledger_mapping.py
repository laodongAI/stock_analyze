from __future__ import annotations

import argparse
import json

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
    report = build_rs_native_ledger_mapping_plan(args.v1_db, args.v2_db)
    with open(args.output, "w", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write(chr(10))
    print(json.dumps({
        "native_mapping_ready": report["native_mapping_ready"],
        "fifo_lot_storage": report["fifo_lot_storage"]["status"],
        "writes_performed": False,
        "output": args.output,
    }, ensure_ascii=False))
    return 0 if report["native_mapping_ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
