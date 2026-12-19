"""Loopback-only live read drill. Synchronize the existing replica, then roll back routing."""
import argparse
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import threading
import time
from urllib.request import urlopen
from unittest.mock import patch

from fastapi import FastAPI
import uvicorn

from scripts.sync_market_v2 import cycle

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app import strategy_v2_composition as api
from backend.strategy_v2.application import backtest_worker
from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter


@patch.dict(os.environ, {})
def run(folder, code, start, end, replica=None, enable_wal=False):
    source = (folder / "store.db").resolve(strict=True)
    target = (replica or folder / "market_v2.db").resolve(strict=True)
    if source.samefile(target):
        raise ValueError("distinct databases required")
    if enable_wal:
        with closing(sqlite3.connect(target.as_uri()+"?mode=rw", uri=True)) as db:
            if not db.execute("SELECT 1 FROM market_snapshot_v2 WHERE source_table='minute_bar'").fetchone():
                raise ValueError("expected an existing market replica")
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("failed to enable WAL on replica")
    os.environ["V1_MARKET_DB_PATH"] = str(source)
    os.environ.pop("V2_MARKET_DB_PATH", None)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/sample")
    def read_only():
        path = api.market_database_path()
        if (backtest_worker.strategy_market_database_path() != path
                or Path(api.v1_eastmoney_deal_reader().database_path) != source
                or Path(api.v1_backtest_preflight().database_path) != Path(path)):
            raise ValueError("market or broker routing mismatch")
        bars = V1SQLiteMarketDataAdapter(path).load(
            asset="stock", code=code, timeframe="5m", start=start, as_of=end)
        return {"replica": Path(path) == target, "count": len(bars.bars), "revision": bars.source_revision}

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/sample"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            def sample():
                with urlopen(url, timeout=10) as response:
                    return json.load(response)
            baseline = sample()
            if not baseline["count"] or baseline["replica"]:
                raise ValueError("missing source sample")
            os.environ["V2_MARKET_DB_PATH"] = str(target)
            before = sample()
            reads, delays = [], []
            with ThreadPoolExecutor(max_workers=1) as pool:
                task = pool.submit(cycle, source, target)
                while not task.done():
                    started = time.monotonic()
                    reads.append(sample())
                    delays.append(time.monotonic() - started)
                    time.sleep(0.25)
                report, status = task.result()
            if status not in (0, 4):
                raise RuntimeError(report.get("error", "sync failed"))
            after = sample()
            os.environ.pop("V2_MARKET_DB_PATH", None)
            rollback = sample()
            if (not before["replica"] or after != dict(baseline, replica=True)
                    or rollback != baseline or not reads or any(r not in (before, after) for r in reads)):
                raise ValueError("read mismatch or partial publication")
            return {"baseline": baseline, "before": before, "after": after, "rollback": rollback,
                    "concurrent_reads": len(reads), "max_read_ms": round(1000 * max(delays), 1),
                    "sync_status": status, "changes": report["changes"]}
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("stock")
    parser.add_argument("start", type=datetime.fromisoformat)
    parser.add_argument("end", type=datetime.fromisoformat)
    parser.add_argument("--replica", type=Path)
    parser.add_argument("--enable-wal", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.folder, args.stock, args.start, args.end, args.replica, args.enable_wal)))
