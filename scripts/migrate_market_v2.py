"""Build a new, independently verifiable V2 market snapshot. No ledger writes."""
import argparse
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3

TABLES = """
universe universe_snapshot daily_bar minute_bar market_tick bond_profile bond_terms
bond_profile_history bond_profile_event_history bond_announcements bond_announcement_sync_state
snapshot sync_state fetch_log behavior_profile_snapshot behavior_discovery_candidate
strength_scan_run strength_scan_item strength_scan_feedback backtest_universe_pool
backtest_universe_pool_snapshot
""".split()


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def build(source: Path, target: Path, *, archive=False):
    source = source.resolve(strict=True)
    target = target.resolve()
    if target.exists():
        raise FileExistsError(target)
    partial = target.with_suffix(target.suffix + ".partial")
    partial.touch(exist_ok=False)
    try:
        with closing(sqlite3.connect(partial.as_uri(), uri=True)) as db:
            db.execute("PRAGMA cache_size=-131072")
            db.execute("ATTACH DATABASE ? AS src", (source.as_uri() + "?mode=ro",))
            db.execute("BEGIN")
            inventory = "legacy_archive_v2" if archive else "market_snapshot_v2"
            tables = TABLES
            if archive:
                tables = [row[0] for row in db.execute(
                    "SELECT name FROM src.sqlite_master WHERE type='table' ORDER BY name"
                ) if not row[0].startswith("sqlite_") and row[0] not in TABLES]
            db.execute(f"""CREATE TABLE {inventory}(
                source_table TEXT PRIMARY KEY, row_count INTEGER NOT NULL,
                captured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            counts = {}
            for name in tables:
                table = quote(name)
                ddl = db.execute("SELECT sql FROM src.sqlite_master WHERE type='table' AND name=?",
                                 (name,)).fetchone()
                if not ddl:
                    raise ValueError(f"missing source table: {name}")
                db.execute(ddl[0])
                columns = [quote(r[1]) for r in db.execute(f"PRAGMA src.table_info({table})")]
                fields = ",".join(columns)
                db.execute(f"INSERT INTO main.{table}(rowid,{fields}) SELECT rowid,{fields} FROM src.{table}")
                changed = " OR ".join(f"a.{col} IS NOT b.{col} OR typeof(a.{col})<>typeof(b.{col})"
                                      for col in columns)
                rows = db.execute(f"SELECT count(*) FROM src.{table}").fetchone()[0]
                copied = db.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
                if rows != copied or db.execute(
                    f"SELECT 1 FROM src.{table} a LEFT JOIN main.{table} b ON a.rowid=b.rowid "
                    f"WHERE b.rowid IS NULL OR {changed} LIMIT 1"
                ).fetchone():
                    raise ValueError(f"content mismatch: {name}")
                for (index,) in db.execute(
                    "SELECT sql FROM src.sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                    (name,),
                ).fetchall():
                    db.execute(index)
                counts[name] = copied
                db.execute(f"INSERT INTO {inventory}(source_table,row_count) VALUES(?,?)",
                           (name, copied))
            db.commit()
            db.execute("DETACH DATABASE src")
            if db.execute("PRAGMA foreign_key_check").fetchone() or db.execute(
                "PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("snapshot integrity check failed")
        # Publish only the verified file and never replace another writer's snapshot.
        target.hardlink_to(partial)
        return counts
    finally:
        partial.unlink(missing_ok=True)


def refresh_quotes(source: Path, target: Path):
    """Follow INSERT OR REPLACE writes, including corrections to earlier bars.

    The replica's last rowid is the committed cursor. In-place UPDATEs and
    reused rowids below the cursor require periodic full reconciliation.
    """
    source, target = source.resolve(strict=True), target.resolve(strict=True)
    if source.samefile(target):
        raise ValueError("distinct market files required")
    result = {}
    with closing(sqlite3.connect(target.as_uri() + "?mode=rw", uri=True, timeout=15)) as db:
        db.execute("ATTACH DATABASE ? AS src", (source.as_uri() + "?mode=ro",))
        db.execute("BEGIN IMMEDIATE")
        counts = dict(db.execute("SELECT source_table,row_count FROM market_snapshot_v2"))
        if set(counts) != set(TABLES):
            raise ValueError("market inventory mismatch")
        for name in ("market_tick", "daily_bar", "minute_bar"):
            schema = [db.execute(
                f"SELECT sql FROM {alias}.sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone() for alias in ("main", "src")]
            if not schema[0] or schema[0] != schema[1]:
                raise ValueError(f"schema mismatch: {name}")
            cursor = db.execute(f"SELECT max(rowid) FROM main.{name}").fetchone()[0]
            if db.execute(f"SELECT count(*) FROM main.{name}").fetchone()[0] != counts[name]:
                raise ValueError(f"target row count drift: {name}")
            info = db.execute(f"PRAGMA main.table_info({name})").fetchall()
            columns = [quote(r[1]) for r in info]
            sql = (f"INSERT INTO main.{name}(rowid,{','.join(columns)}) "
                   f"SELECT rowid,* FROM src.{name} WHERE rowid > ?")
            # Only replace matching primary keys. Do not evict unrelated rows
            # via a conflict on another unique index.
            keys = [quote(r[1]) for r in info if r[5]]
            if not keys:
                raise ValueError(f"missing primary key: {name}")
            match = " AND ".join(f"a.{key}=b.{key}" for key in keys)
            bound = (cursor if cursor is not None else 0,)
            db.execute(f"DELETE FROM main.{name} WHERE rowid IN ("
                       f"SELECT b.rowid FROM src.{name} a JOIN main.{name} b ON {match} "
                       "WHERE a.rowid > ?)", bound)
            written = db.execute(sql, bound).rowcount
            total = db.execute(f"SELECT count(*) FROM main.{name}").fetchone()[0]
            if total != db.execute(f"SELECT count(*) FROM src.{name}").fetchone()[0]:
                raise ValueError(f"source deletion or cursor drift requires review: {name}")
            if written:
                db.execute("UPDATE market_snapshot_v2 SET row_count=?,captured_at=CURRENT_TIMESTAMP "
                           "WHERE source_table=?", (total, name))
            result[name] = {"written": written, "cursor": db.execute(
                f"SELECT max(rowid) FROM main.{name}").fetchone()[0]}
        db.commit()
    return result


def _review_pruned_minutes(db, match, changed):
    """Permit only archived 1m rows preceding the collector's five retained dates."""
    dates = [row[0] for row in db.execute("""
        SELECT DISTINCT substr(dt,1,10) FROM src.minute_bar WHERE period='1'
        ORDER BY 1 DESC LIMIT 5""")]
    if len(dates) != 5:
        raise ValueError("insufficient retained minute dates")
    for day in dates:
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("invalid minute date")
    # Compare each missing business key with the independent backup, including
    # SQLite storage classes. A reused rowid must not hide a newer deletion.
    for period, stamp, archived in db.execute(f"""
        SELECT b.period,b.dt,EXISTS(
            SELECT 1 FROM reviewed.minute_bar a WHERE {match} AND NOT ({changed}))
        FROM delta d JOIN main.minute_bar b ON b.rowid=d.id
        WHERE NOT EXISTS (SELECT 1 FROM src.minute_bar a WHERE {match})"""):
        if (period != "1" or not archived or not isinstance(stamp, str)
                or date.fromisoformat(stamp[:10]) >= date.fromisoformat(dates[-1])):
            raise ValueError("source deletion outside backed-up 1m retention window")


def refresh(source: Path, target: Path, *, allow_delete=False, minute_backup=None):
    """Reconcile an existing replica against one pinned read snapshot.

    Scan all rows so late corrections are visible. Only write changed rows.
    Run outside the quote polling loop, never on a trading request.
    """
    source, target = source.resolve(strict=True), target.resolve(strict=True)
    if source.samefile(target):
        raise ValueError("distinct market files required")
    changes = {}
    with closing(sqlite3.connect(target.as_uri() + "?mode=rw", uri=True, timeout=15)) as db:
        db.execute("ATTACH DATABASE ? AS src", (source.as_uri() + "?mode=ro",))
        if minute_backup is not None:
            backup = minute_backup.resolve(strict=True)
            if allow_delete or backup.samefile(source) or backup.samefile(target):
                raise ValueError("separate minute backup required with deletion protection")
            db.execute("ATTACH DATABASE ? AS reviewed", (backup.as_uri() + "?mode=ro",))
        db.execute("BEGIN IMMEDIATE")
        inventory = dict(db.execute("SELECT source_table,row_count FROM market_snapshot_v2"))
        if set(inventory) != set(TABLES):
            raise ValueError("market inventory mismatch")
        db.execute("CREATE TEMP TABLE delta(id INTEGER PRIMARY KEY, action TEXT)")
        for name in TABLES:
            table = quote(name)
            schema = [db.execute(
                f"SELECT sql FROM {alias}.sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone() for alias in ("main", "src")]
            if not schema[0] or schema[0] != schema[1]:
                raise ValueError(f"schema mismatch: {name}")
            info = db.execute(f"PRAGMA main.table_info({table})").fetchall()
            columns = [quote(row[1]) for row in info]
            keys = [quote(row[1]) for row in info if row[5]]
            fields = ",".join(columns)
            changed = " OR ".join(
                f"a.{col} IS NOT b.{col} OR typeof(a.{col})<>typeof(b.{col})" for col in columns
            )
            db.execute("DELETE FROM delta")
            db.execute(f"""
                INSERT INTO delta SELECT a.rowid,
                CASE WHEN b.rowid IS NULL THEN 'inserted' ELSE 'updated' END
                FROM src.{table} a LEFT JOIN main.{table} b ON b.rowid=a.rowid
                WHERE b.rowid IS NULL OR {changed}""")
            db.execute(f"""INSERT INTO delta SELECT b.rowid,'deleted' FROM main.{table} b
                LEFT JOIN src.{table} a ON a.rowid=b.rowid WHERE a.rowid IS NULL""")
            stats = dict(db.execute("SELECT action,count(*) FROM delta GROUP BY action"))
            if not allow_delete and (stats.get("deleted") or stats.get("updated")):
                # REPLACE can move a business key to another rowid. A reused
                # rowid can also hide a real deletion. Check every old delta key.
                missing = stats.get("deleted")
                if keys:
                    match = " AND ".join(f"a.{k}=b.{k}" for k in keys)
                    missing = db.execute(
                        f"SELECT 1 FROM delta d JOIN main.{table} b ON b.rowid=d.id "
                        f"WHERE NOT EXISTS (SELECT 1 FROM src.{table} a WHERE {match}) LIMIT 1"
                    ).fetchone()
                if missing and minute_backup is not None and name == "minute_bar" and keys:
                    _review_pruned_minutes(db, match, changed)
                elif missing:
                    raise ValueError(f"source deletion requires review: {name}")
            count = db.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
            if count != inventory[name]:
                raise ValueError(f"target row count drift: {name}")
            if not stats:
                continue
            db.execute(f"DELETE FROM main.{table} WHERE rowid IN (SELECT id FROM delta)")
            db.execute(f"""INSERT INTO main.{table}(rowid,{fields}) SELECT rowid,{fields}
                FROM src.{table} WHERE rowid IN (SELECT id FROM delta)""")
            count = db.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
            if count != db.execute(f"SELECT count(*) FROM src.{table}").fetchone()[0] or db.execute(
                f"SELECT 1 FROM delta d JOIN src.{table} a ON a.rowid=d.id "
                f"LEFT JOIN main.{table} b ON b.rowid=d.id WHERE b.rowid IS NULL OR {changed} LIMIT 1"
            ).fetchone():
                raise ValueError(f"content mismatch: {name}")
            db.execute("UPDATE market_snapshot_v2 SET row_count=?,captured_at=CURRENT_TIMESTAMP "
                       "WHERE source_table=?", (count, name))
            changes[name] = {k: stats.get(k, 0) for k in ("inserted", "updated", "deleted")}
        if db.execute("PRAGMA main.foreign_key_check").fetchone():
            raise ValueError("market foreign key mismatch")
        db.commit()
    return changes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--archive", action="store_true",
                        help="Preserve all non-market tables separately as historical evidence")
    parser.add_argument("--refresh", action="store_true", help="Update an existing market replica")
    parser.add_argument("--allow-delete", action="store_true", help="Mirror reviewed source deletions")
    args = parser.parse_args()
    if (args.archive and args.refresh) or (args.allow_delete and not args.refresh):
        parser.error("refresh is market-only and allow-delete requires refresh")
    if args.refresh:
        print(json.dumps(refresh(args.source, args.target, allow_delete=args.allow_delete), sort_keys=True))
        raise SystemExit(0)
    print(json.dumps(build(args.source, args.target, archive=args.archive), sort_keys=True))
