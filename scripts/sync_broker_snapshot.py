"""Refresh only a dedicated V2 broker evidence database, then check reader parity."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from backend.strategy_v2.infrastructure.broker_deal_snapshot import BrokerSnapshotReader, refresh
from backend.strategy_v2.infrastructure.v1_eastmoney_deal_reader import V1EastMoneyDealReader


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    result = refresh(args.source, args.target)
    old = V1EastMoneyDealReader(str(args.source)).load_deals(limit=10000)
    new = BrokerSnapshotReader(str(args.target)).load_deals(limit=10000)
    if any(old[k] != new[k] for k in ("rows", "missing_deal_id_count", "row_count")):
        raise ValueError("broker evidence projection mismatch or source changed")
    print(json.dumps({**result, "reader_parity": True, "candidate_rows": new["row_count"]}))
