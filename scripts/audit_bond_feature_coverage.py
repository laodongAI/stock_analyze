from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.strategy_v2.infrastructure.v1_bond_feature_coverage_audit import (
    V1BondFeatureCoverageAuditor,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only audit of historical convertible-bond feature coverage and units."
    )
    parser.add_argument("--database", default="data_cache/store.db")
    parser.add_argument("--start", help="Inclusive timestamp/date lower bound")
    parser.add_argument("--end", help="Inclusive timestamp/date upper bound")
    parser.add_argument("--code", action="append", dest="codes", help="Bond code; may be repeated")
    parser.add_argument("--sample-limit", type=int, default=50000)
    args = parser.parse_args()
    report = V1BondFeatureCoverageAuditor(args.database).audit(
        start=args.start, end=args.end, codes=args.codes, sample_limit=args.sample_limit,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
