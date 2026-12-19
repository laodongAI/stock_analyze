"""Read-only diagnostic for the replica's latest tick batch, never trading approval.

Run python -m scripts.check_market_execution SOURCE TARGET. Exit 2/4 retains
sync/data alerts. Exit 5 indicates missing execution evidence on a fresh replica.
"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

from scripts import sync_market_v2 as sync

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from backend.strategy_v2.infrastructure.v1_execution_constraints import (
    V1ExecutionConstraintProvider, continuous_status,
)


def latest_evidence(target, watermark, at):
    """Diagnose only symbols in one batch. Never infer status from price or time."""
    target = Path(target).resolve()
    result = {"scope": "latest_tick_batch", "blockers": [], "rows": 0, "verified": 0}
    blockers = result["blockers"]
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        columns = {row[1] for row in db.execute("PRAGMA table_info(market_tick)")}
        if not {"ts", "code", "trading_status", "market_phase"} <= columns:
            blockers.append("TICK_SCHEMA_INCOMPLETE")
            return result
        stamp = db.execute("SELECT MAX(ts) FROM market_tick").fetchone()[0]
        result["timestamp"] = stamp
        if not stamp or stamp != watermark:
            blockers.append("TICK_WATERMARK_MISMATCH")
            return result
        if not sync.current(stamp, at, 120):
            blockers.append("TICK_STALE_OR_INVALID")
        rows = db.execute("""SELECT code,trading_status,market_phase FROM market_tick
                             WHERE ts=? ORDER BY code""", (stamp,)).fetchall()
        result["rows"] = len(rows)
        provider = V1ExecutionConstraintProvider(str(target))
        reasons = Counter()
        for code, status, phase in rows:
            if not str(status or "").strip() or not str(phase or "").strip():
                reasons["MISSING_STATUS_OR_PHASE"] += 1
            elif not continuous_status(status, phase):
                reasons["NOT_VERIFIED_CONTINUOUS"] += 1
            elif not sync.current(stamp, at, 120):
                reasons["STALE_OR_INVALID_TICK"] += 1
            else:
                evidence = provider.for_timestamp(code=code, timestamp=at)
                if evidence.status_trusted and not evidence.is_suspended and evidence.limits_trusted:
                    result["verified"] += 1
                else:
                    reasons[evidence.reason] += 1
        result["unverified_reasons"] = dict(reasons)
        if not rows or reasons:
            blockers.append("EXECUTION_EVIDENCE_INCOMPLETE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            blockers.append("REPLICA_CHANGED_DURING_CHECK")
    return result


def check(source, target):
    report, code = sync.cycle(source, target, check=True)
    if code == 2:
        return report, code
    evidence = latest_evidence(target, report["watermarks"]["tick"], sync.now())
    report["execution_evidence"] = evidence
    return report, code or (5 if evidence["blockers"] else 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        report, code = check(args.source, args.target)
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        report, code = {"error": str(exc)}, 2
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
