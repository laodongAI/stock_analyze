"""Read-only first-entry replay for migrated rs_node_kdj versions on closed 5m bars.

Explicit historical sessions include warm-up. The last session is scored from
a flat position at each point. Neither the candidate pool nor fills are inferred.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from backend.strategy_v2.application.entry_exit_evaluators import evaluate_entry_state
from backend.strategy_v2.application.native_context_features import derive_index_context_features
from backend.strategy_v2.application.native_forming_kdj import derive_v1_forming_15m_kdj
from backend.strategy_v2.application.serialization import content_hash
from backend.strategy_v2.infrastructure.v1_market_data_adapter import EXCHANGE_TZ, V1SQLiteMarketDataAdapter
from scripts.backfill_market_v2 import slots


def contracts(db):
    results = {}
    for version, payload in db.execute("""SELECT source_version,target_json FROM v1_migration_manifest
        WHERE source_family='strategy_set_store' AND source_id='rs_node_kdj' ORDER BY source_version"""):
        target = json.loads(payload)
        row = db.execute("""SELECT bindings_json,dependency_json,content_hash FROM strategy_suite_versions
            WHERE suite_id=? AND version=?""", (target["suite_id"], target["suite_version"])).fetchone()
        if not row or row[2] != target["suite_hash"] or row[2] != content_hash({
                "bindings": json.loads(row[0]), "dependencies": json.loads(row[1])}):
            raise ValueError("suite digest mismatch")
        binding = json.loads(row[0])["buy"]
        if binding != target["assets"]["buy"]:
            raise ValueError("migration binding mismatch")
        row = db.execute("""SELECT expression_json,metadata_json,dependency_json,content_hash
            FROM strategy_versions WHERE asset_id=? AND version=?""",
                         (binding["asset_id"], binding["version"])).fetchone()
        if not row or row[3] != binding["content_hash"] or row[3] != content_hash({
                "expression": json.loads(row[0]), "metadata": json.loads(row[1]),
                "dependencies": json.loads(row[2])}):
            raise ValueError("entry digest mismatch")
        rule = json.loads(row[1])["native_contract"]
        if (rule["source"]["strategy_id"] != "rs_node_kdj" or str(rule["source"]["version"]) != str(version)
                or rule["entry_style"] != "kdj_node" or rule["parameters"].get("gate_mode") != "red"
                or rule["parameters"].get("require_stock_entry") is not False):
            raise ValueError("unsupported entry dependencies")
        results[str(version)] = (rule, target["suite_hash"])
    if not results:
        raise ValueError("missing migrated KDJ contracts")
    return results


def features(bonds, index):
    at = bonds[-1].timestamp
    if at != index[-1].timestamp:
        raise ValueError("as-of mismatch")
    def source(bars):
        return dict(as_of=at, price_basis="raw", source="sqlite_5m_close",
                    source_revision=content_hash([[b.timestamp.isoformat(), b.open, b.high, b.low,
                                                   b.close, b.volume] for b in bars]))
    result = derive_v1_forming_15m_kdj(bond_5m_bars=bonds, **source(bonds))
    # Red regime depends only on closes. Do not certify unknown index volume.
    context = derive_index_context_features(index_5m_bars=index, volume_trusted=False, **source(index))
    meta = result["__meta__"]
    for key in ("idx_available", "idx_regime15"):
        result[key] = context[key]
        for quality in ("feature_validity", "feature_fresh", "feature_warmup_complete", "feature_provenance"):
            meta[quality][key] = context["__meta__"][quality][key]
    meta["source_revision"] = content_hash([meta["source_revision"], context["__meta__"]["source_revision"]])
    return result


def replay(folder, days, symbols, index_code="399006"):
    if len(days) < 4 or days != sorted(set(days)) or not symbols or len(set(symbols)) != len(symbols):
        raise ValueError("provide ordered unique sessions including warm-up and distinct symbols")
    with closing(sqlite3.connect((folder / "strategy_v2.db").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        rules = contracts(db)
    market = (folder / "market_v2.db").resolve(strict=True)
    with closing(sqlite3.connect(market.as_uri() + "?mode=ro", uri=True)) as guard:
        version = guard.execute("PRAGMA data_version").fetchone()
        sessions = [row[0] for row in guard.execute("""
            SELECT DISTINCT substr(dt,1,10) FROM minute_bar
            WHERE asset='index' AND code=? AND period='5' AND dt>=? AND dt<?
            ORDER BY 1""", (index_code, str(days[0]), f"{days[-1]} 23:59:59"))]
        if sessions != [str(day) for day in days]:
            raise ValueError("sessions differ from stored index trading dates")
        adapter = V1SQLiteMarketDataAdapter(str(market), minute_label="close")
        report = _score(adapter, rules, days, symbols, index_code)
        if guard.execute("PRAGMA data_version").fetchone() != version:
            raise ValueError("market changed during replay")
        return report


def _score(adapter, rules, days, symbols, index_code):
    grid = [datetime.fromisoformat(t).replace(tzinfo=EXCHANGE_TZ) for day in days for t in slots(day, 5)]
    def series(asset, symbol):
        bars = adapter.load(asset=asset, code=symbol, timeframe="5m", start=grid[0], as_of=grid[-1]).bars
        if [bar.timestamp for bar in bars] != grid:
            raise ValueError(f"incomplete or misaligned {asset}/{symbol} warmup or session")
        return bars
    idx = series("index", index_code)
    events = []
    checks = Counter()
    for code in sorted(symbols):
        bars = series("bond", code)
        for i in range(len(grid) - 48, len(grid)):
            snapshot = features(bars[:i+1], idx[:i+1])
            decisions = {v: evaluate_entry_state(rule, snapshot, {"filled_stage": 0})
                         for v, (rule, _) in rules.items()}
            if any(d["action"] == "BUY" for d in decisions.values()):
                if i == len(grid) - 1:
                    checks["no_next_bar"] += 1
                else:
                    candidates = adapter.execution_bars(asset="bond", code=code, timeframe="5m",
                                                        start=grid[i+1], as_of=grid[i+1])
                    if len(candidates) != 1 or candidates[0].timestamp != grid[i+1]:
                        raise ValueError("next bar changed")
                    bar = candidates[0]
                    checks["candidate_bars"] += 1
                    for field in ("volume_trusted", "status_trusted", "limits_trusted"):
                        checks[field] += int(getattr(bar, field))
            events.append([code, grid[i].isoformat(), snapshot["__meta__"]["source_revision"], decisions])
    return {
        "scope": "migrated_first_entry_only", "minute_label": "close", "execution_enabled": False,
        "symbols": sorted(symbols), "index": index_code, "sessions": [str(d) for d in days],
        "suite_hashes": {v: h for v, (_, h) in rules.items()},
        "points": len(events), "digest": content_hash(events), "execution_evidence": dict(checks),
        "results": {v: dict(Counter(e[3][v]["reason_code"] for e in events)) for v in rules},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--sessions", type=date.fromisoformat, nargs="+", required=True)
    parser.add_argument("--symbols", nargs="+", required=True)
    args = parser.parse_args()
    print(json.dumps(replay(args.folder, args.sessions, args.symbols), sort_keys=True))
