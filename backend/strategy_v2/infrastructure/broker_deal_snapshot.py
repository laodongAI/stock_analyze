"""Independently readable, bounded-lifetime OCR evidence projection. No ledger writes."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from backend.strategy_v2.application.errors import V1EastMoneyDealReadError
from backend.strategy_v2.infrastructure.v1_eastmoney_deal_reader import V1EastMoneyDealReader

FIELDS = "id,trade_date,ts,code,side,price,num,amount,deal_no,order_no,raw"
MAX_AGE = 900


def _digest(rows):
    return sha256(json.dumps(rows, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _verify(db, *, check_time=True):
    meta = db.execute("SELECT source,started,row_count,digest FROM broker_snapshot WHERE id=1").fetchone()
    if not meta or (check_time and not 0 <= time.time() - meta[1] <= MAX_AGE):
        raise V1EastMoneyDealReadError("missing or stale V2 broker snapshot")
    rows = [tuple(r) for r in db.execute(f"SELECT {FIELDS} FROM em_deal ORDER BY id")]
    if len(rows) != meta[2] or _digest(rows) != meta[3]:
        raise V1EastMoneyDealReadError("V2 broker snapshot content mismatch")
    return meta, rows


def _project(row):
    # Never copy shareholder identifiers or the full original OCR payload.
    try:
        raw = json.loads(row[-1] or "{}")
    except (ValueError, TypeError):
        raw = {}
    value = raw.get("fee") if isinstance(raw, dict) else None
    if value is None and isinstance(raw, dict):
        value = raw.get("手续费")
    fees = {"fee": value} if isinstance(value, (float, int)) else {}
    return (*row[:-1], json.dumps(fees, allow_nan=False))


def refresh(source: Path, target: Path):
    source, target = source.resolve(strict=True), target.resolve()
    if target.exists() and source.samefile(target):
        raise ValueError("distinct broker snapshot required")
    with closing(sqlite3.connect(target.as_uri() + "?mode=rwc", uri=True, timeout=10)) as db:
        db.execute("BEGIN IMMEDIATE")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        existing = []
        if tables:
            if tables != {"broker_snapshot", "em_deal"}:
                raise ValueError("dedicated broker database required")
            meta, existing = _verify(db, check_time=False)
            if meta[0] != str(source):
                raise ValueError("different broker source")
        else:
            db.execute("""CREATE TABLE broker_snapshot(id INTEGER PRIMARY KEY CHECK(id=1),
                         source TEXT,started REAL,row_count INTEGER,digest TEXT)""")
            db.execute(f"CREATE TABLE em_deal(id INTEGER PRIMARY KEY,{FIELDS[3:]})")
        started = time.time()
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            src.execute("BEGIN")
            if src.execute("SELECT 1 FROM sqlite_master WHERE name IN "
                           "('broker_snapshot','legacy_archive_v2','market_snapshot_v2')").fetchone():
                raise ValueError("expected active collector, not an archive or replica")
            rows = [_project(r) for r in src.execute(f"SELECT {FIELDS} FROM em_deal ORDER BY id")]
        if rows[:len(existing)] != existing:
            raise ValueError("review changed or removed broker rows")
        db.executemany("INSERT INTO em_deal VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows[len(existing):])
        db.execute("INSERT OR REPLACE INTO broker_snapshot VALUES(1,?,?,?,?)",
                   (str(source), started, len(rows), _digest(rows)))
        _verify(db)
        db.commit()
    return {"rows": len(rows), "inserted": len(rows) - len(existing),
            "missing_deal_id_count": sum(not str(r[8] or "").strip() for r in rows)}


class BrokerSnapshotReader(V1EastMoneyDealReader):
    """Use the existing normalization contract on a pinned and verified projection."""

    def __init__(self, database_path):
        super().__init__(database_path)

    def _connect(self):
        db = super()._connect()
        try:
            db.execute("BEGIN")
            _verify(db)
            return db
        except sqlite3.Error as exc:
            db.close()
            raise V1EastMoneyDealReadError("invalid V2 broker snapshot") from exc
        except Exception:
            db.close()
            raise

    def load_deals(self, *, limit=2000):
        result = super().load_deals(limit=limit)
        result["source"] = "v2_broker_snapshot"
        return result
