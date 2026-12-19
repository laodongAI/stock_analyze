"""Run periodic market replica reconciliation outside the quote collector.

Use python -m scripts.sync_market_v2 SOURCE TARGET [--watch | --check].
Exit 2 indicates missing, failed or expired sync, 3 a competing worker,
4 an expired or missing market series. Times in the report use UTC+08.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import time

from scripts.migrate_market_v2 import build, refresh


ZONE = timezone(timedelta(hours=8))


def now():
    return datetime.now(ZONE).replace(microsecond=0)


def watermarks(target):
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        marks = {"tick": db.execute("SELECT max(ts) FROM market_tick").fetchone()[0]}
        for group, sql in (
            ("daily", "SELECT asset,max(date) FROM daily_bar GROUP BY asset"),
            ("minute", "SELECT asset,max(dt) FROM minute_bar GROUP BY asset"),
        ):
            for asset in ("stock", "bond"):
                marks[f"{group}/{asset}"] = None
            marks.update({f"{group}/{asset}": stamp for asset, stamp in db.execute(sql)})
        return marks


def health(state, at, max_age, data_age):
    report = dict(state)
    stamp = state.get("snapshot_started")
    elapsed = (at - datetime.fromisoformat(stamp)).total_seconds() if stamp else None
    report["sync_age_seconds"] = elapsed
    report["sync_stale"] = elapsed is None or not 0 <= elapsed <= max_age
    expired = []
    for series, value in state.get("watermarks", {}).items():
        try:
            point = datetime.fromisoformat(value)
            if point.tzinfo is None:
                point = point.replace(tzinfo=ZONE)
            if 0 <= (at - point).total_seconds() <= data_age:
                continue
        except (ValueError, TypeError):
            pass
        expired.append(series)
    report["data_alerts"] = sorted(expired)
    if report["sync_stale"] or state.get("failures"):
        return report, 2
    return report, 4 if expired else 0


def read_state(db):
    row = db.execute("SELECT payload FROM status WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def cycle(source, target, *, check=False, max_age=900, data_age=172800):
    source, target = source.resolve(), target.resolve()
    sidecar = target.with_name(target.name + ".sync.sqlite")
    if sidecar.exists() and target.exists() and target.samefile(sidecar):
        raise ValueError("state must be separate from target")
    if source in (target, sidecar) or (source.exists() and any(
        p.exists() and source.samefile(p) for p in (target, sidecar)
    )):
        raise ValueError("distinct source, target and state files required")
    if check and not sidecar.exists():
        return health({}, now(), max_age, data_age)
    mode = "ro" if check else "rwc"
    with closing(sqlite3.connect(sidecar.as_uri() + "?mode=" + mode, uri=True, timeout=0.5)) as db:
        if not check:
            try:
                # A process crash releases the lock and preserves the last committed report.
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    return {"error": "worker busy"}, 3
                raise
            db.execute("CREATE TABLE IF NOT EXISTS status(id INTEGER PRIMARY KEY, payload TEXT)")
        state = read_state(db)
        if state and state.get("source") != str(source):
            return {"error": "replica bound to another source"}, 2
        if check:
            if not source.is_file() or not target.is_file():
                return {"error": "source or target missing"}, 2
            return health(state, now(), max_age, data_age)
        start = now().isoformat()
        try:
            if target.exists():
                result = {"changes": refresh(source, target)}
            else:
                result = {"created": build(source, target)}
            state = dict(result, source=str(source), snapshot_started=start,
                         watermarks=watermarks(target), failures=0, completed=now().isoformat())
        except (OSError, sqlite3.Error, ValueError) as exc:
            state.update(source=str(source), failures=state.get("failures", 0) + 1,
                         failed_at=now().isoformat(), error=str(exc))
        db.execute("INSERT OR REPLACE INTO status VALUES(1,?)", (json.dumps(state),))
        db.commit()
        return health(state, now(), max_age, data_age)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true")
    mode.add_argument("--check", action="store_true")
    parser.add_argument("--interval", type=int, default=300)
    parser.add_argument("--max-age", type=int, default=900)
    parser.add_argument("--data-age", type=int, default=172800,
                        help="Wall-clock seconds, no trading calendar adjustment")
    args = parser.parse_args()
    if min(args.interval, args.max_age, args.data_age) <= 0:
        parser.error("all durations must be positive seconds")
    failures = 0
    while True:
        try:
            report, code = cycle(args.source, args.target, check=args.check,
                                 max_age=args.max_age, data_age=args.data_age)
        except (OSError, sqlite3.Error, ValueError) as exc:
            report, code = {"error": str(exc)}, 2
        print(json.dumps(report, sort_keys=True), flush=True)
        if not args.watch or code == 3:
            return code
        failures = min(failures + 1, 4) if code == 2 else 0
        time.sleep(args.interval * 2**failures)


if __name__ == "__main__":
    raise SystemExit(main())
