"""Read-only post-migration coverage and market replay smoke checks."""
import argparse
from contextlib import ExitStack, closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter


def table_counts(db):
    return {name: db.execute('SELECT count(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not name.startswith("sqlite_")}


def rehearsal_readers(source, market):
    """Exercise configuration in the standalone verifier, including rollback."""
    from app import strategy_v2_composition as api
    from backend.strategy_v2.application import backtest_worker as worker

    readers = []
    with patch.dict(os.environ, V1_MARKET_DB_PATH=str(source)):
        for expected in (source, market, source):
            if expected == source:
                os.environ.pop("V2_MARKET_DB_PATH", None)
            else:
                os.environ["V2_MARKET_DB_PATH"] = str(market)
            path = api.market_database_path()
            if path != worker.strategy_market_database_path() or Path(path) != expected:
                raise ValueError("API or backtest market routing mismatch")
            if Path(api.v1_eastmoney_deal_reader().database_path) != source:
                raise ValueError("broker evidence path changed")
            readers.append(V1SQLiteMarketDataAdapter(path))
    return readers


def verify(source, market, archive, strategy, as_of, rehearse=False):
    if as_of.tzinfo is None:
        raise ValueError("as_of must include timezone")
    paths = [path.resolve(strict=True) for path in (source, market, archive, strategy)]
    if len(set(paths)) != 4:
        raise ValueError("four distinct databases required")
    with ExitStack() as stack:
        old, quotes, history, target = [
            stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
            for path in paths
        ]
        for db in (old, quotes, history, target):
            db.execute("BEGIN")
        original = table_counts(old)
        parts = []
        for db, inventory in ((quotes, "market_snapshot_v2"), (history, "legacy_archive_v2")):
            counts = table_counts(db)
            counts.pop(inventory)
            if counts != dict(db.execute(f"SELECT source_table,row_count FROM {inventory}")):
                raise ValueError(f"inventory mismatch: {inventory}")
            parts.append(counts)
        if parts[0].keys() & parts[1].keys() or original != parts[0] | parts[1]:
            raise ValueError("source coverage mismatch")
        readers = rehearsal_readers(*paths[:2]) if rehearse else [
            V1SQLiteMarketDataAdapter(str(path)) for path in paths[:2]
        ]
        samples = []
        for asset, code, period in old.execute("""
            SELECT asset,min(code),'1d' FROM daily_bar GROUP BY asset
            UNION ALL SELECT asset,min(code),period||'m' FROM minute_bar GROUP BY asset,period
        """):
            a, *others = [reader.load(asset=asset, code=code, timeframe=period, as_of=as_of, limit=100)
                    for reader in readers]
            if not a.bars or any(a != other for other in others):
                raise ValueError(f"market replay mismatch: {asset}/{code}/{period}")
            samples.append([asset, period, len(a.bars)])
        if not samples:
            raise ValueError("no market data")
        return {"as_of": as_of.isoformat(), "source_tables": len(original),
                "source_rows": sum(original.values()), "market_rows": sum(parts[0].values()),
                "archive_rows": sum(parts[1].values()), "market_samples": samples,
                "strategy_inventory": table_counts(target),
                "routing_rehearsed": rehearse, "execution_parity_checked": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "market", "archive", "strategy"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--as-of", type=datetime.fromisoformat, required=True)
    parser.add_argument("--rehearse", action="store_true", help="Check API and worker routing and rollback")
    print(json.dumps(verify(**vars(parser.parse_args())), indent=2))
