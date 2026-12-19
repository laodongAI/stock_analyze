"""Collect or reconcile existing intraday series against independent 5m bars.

Only provider bars are inserted, never synthetic resamples. Use a dedicated
evidence directory per day. Run from the repository root with python -m.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime
import json
import math
from pathlib import Path
import sqlite3
import time

from scripts.backfill_market_v2 import effective_bond_stock_scope, sina, slots, valid_group


INDEX = {"000001": "sh000001", "399006": "sz399006"}
PERIODS = (1, 5, 15, 30, 60)


def audit_session(db, day):
    """Compare the current profile scope to stored close slots, including absent series.

    A missing slot can reflect a suspension. This is not a trading-status feed.
    """
    scope = effective_bond_stock_scope(day, connection=db)
    expected = set(slots(day, 5))
    report = {"day": str(day), "basis": "current_profile", "execution_enabled": False}
    for asset, codes in (("bond", scope["bond_codes"]), ("stock", scope["stock_codes"]),
                         ("sector", scope["stock_industries"].values())):
        universe = set(codes)
        daily = {row[0] for row in db.execute(
            "SELECT code FROM daily_bar WHERE asset=? AND date=?", (asset, str(day)))}
        observed = {}
        for code, dt in db.execute("""
            SELECT code,dt FROM minute_bar WHERE asset=? AND period='5'
                AND dt BETWEEN ? AND ?""", (asset, str(day), f"{day} 15:00:00")):
            if code in universe and dt in expected:
                observed.setdefault(code, set()).add(dt)
        report[asset] = {
            "scope_count": len(universe), "daily_missing": sorted(universe - daily),
            "missing_5m": sorted(universe - observed.keys()),
            "partial_5m_counts": {c: len(t) for c, t in observed.items() if t != expected},
            "complete_5m": sum(t == expected for t in observed.values()),
        }
    return report


def targets(db, day):
    scope = effective_bond_stock_scope(day, connection=db)
    active = {"stock": set(scope["stock_codes"]), "bond": set(scope["bond_codes"]), "index": set(INDEX)}
    work = set()
    for asset, code, period in db.execute(
        "SELECT asset,code,period FROM minute_bar WHERE dt<? GROUP BY asset,code,period", (day.isoformat(),)
    ):
        if code not in active.get(asset, ()) or period not in {"1", "15", "30", "60"}:
            continue
        if not db.execute("SELECT 1 FROM minute_bar WHERE asset=? AND code=? AND period=? AND dt BETWEEN ? AND ?",
                          (asset, code, period, day.isoformat(), f"{day} 15:00:00")).fetchone():
            work.add((asset, code, int(period)))
    for code in active["stock"]:
        if not code.startswith(("0", "3", "6")):
            continue
        if not db.execute("SELECT 1 FROM minute_bar WHERE asset='stock' AND code=? AND period='5' "
                          "AND dt BETWEEN ? AND ?", (code, day.isoformat(), f"{day} 15:00:00")).fetchone():
            work.update({("stock", code, 1), ("stock", code, 5)})
    return sorted(work)


def collect(work, folder, day):
    folder.mkdir(parents=True, exist_ok=True)
    stamp = day.strftime("%Y%m%d")
    counts = Counter()
    failures = 0
    for asset, code, period in work:
        path = folder / f"{asset}-{code}-{period}.json"
        if path.exists():
            continue
        symbol = (sina.stock_symbol(code) if asset == "stock" else
                  sina.bond_symbol(code) if asset == "bond" else INDEX[code])
        try:
            frame = sina.minute_window(asset, symbol, period, stamp, stamp)
            if not frame.empty:
                frame.to_json(path, orient="records", date_format="iso")
            counts["empty" if frame.empty else "collected"] += 1
            failures = 0
        except Exception as exc:
            failures += 1
            counts[type(exc).__name__] += 1
            if failures >= 4 or type(exc).__name__ == "SourceCooldownError":
                break
        time.sleep(0.4)
    return dict(counts)


def load(folder, day):
    evidence = {}
    for path in sorted(folder.glob("*.json")):
        asset, code, value = path.stem.split("-")
        period = int(value)
        if (asset not in {"bond", "stock", "index"} or period not in PERIODS
                or len(code) != 6 or not code.isascii() or not code.isdigit()
                or (asset == "index" and code not in INDEX) or (asset, code, period) in evidence):
            raise ValueError(f"invalid series {path.name}")
        times = set(slots(day, period))
        rows = evidence[asset, code, period] = {}
        for row in json.loads(path.read_text(encoding="utf8")):
            stamp = str(datetime.fromisoformat(row["datetime"]))
            values = tuple(row[k] for k in ("open", "high", "low", "close", "volume"))
            if (stamp not in times or stamp in rows
                    or not all(type(v) in (float, int) and math.isfinite(v) for v in values)
                    or not valid_group([values], values, expected=1)):
                raise ValueError(f"invalid or duplicate row in {path.name}: {stamp}")
            rows[stamp] = values
    return evidence


def plan(db, day, evidence):
    changes = []
    rejected = Counter()
    for asset, code in sorted({(a, c) for a, c, _ in evidence}):
        existing = {(int(row[0]), row[1]): tuple(row[2:]) for row in db.execute(
            """SELECT period,dt,open,high,low,close,volume,volume_source,volume_unit,volume_mode,volume_period
               FROM minute_bar WHERE asset=? AND code=? AND dt BETWEEN ? AND ?""",
            (asset, code, str(day), f"{day} 15:00:00"))}
        one = evidence.get((asset, code, 1), {})
        five = evidence.get((asset, code, 5), {})
        times = slots(day, 1)
        verified = {}
        for i, end in enumerate(slots(day, 5)):
            old = existing.get((5, end))
            if old and (old[5] not in {"sina_kline", "eastmoney_push2his"}
                        or old[6:] != ("手", "per_bar", "5")):
                rejected["unverified_5m_source"] += 1
                continue
            ref = old[:5] if old else five.get(end)
            if old:
                verified[end] = ref
            if not one and not five:
                continue
            window = times[i*5:i*5+5]
            if not valid_group([one.get(t) for t in window], ref, expected=5):
                rejected["incomplete_or_conflicting_5m"] += 1
                continue
            if any((1, t) in existing and existing[1, t] != (*one[t], "sina_kline", "手", "per_bar", "1")
                   for t in window):
                rejected["existing_1m_conflict"] += 1
                continue
            if not old:
                daily = db.execute("SELECT high,low FROM daily_bar WHERE asset=? AND code=? AND date=?",
                                   (asset, code, str(day))).fetchone()
                if not daily or not daily[0] >= ref[1] >= ref[2] >= daily[1] > 0:
                    rejected["daily_range_unverified"] += 1
                    continue
                changes.append((asset, code, "5", end, *ref, "5"))
                verified[end] = ref
            changes.extend((asset, code, "1", t, *one[t], "1") for t in window if (1, t) not in existing)
        for period in (15, 30, 60):
            series = evidence.get((asset, code, period), {})
            n = period // 5
            for i, end in enumerate(slots(day, period)):
                if (period, end) in existing or end not in series:
                    continue
                group = slots(day, 5)[i*n:i*n+n]
                if valid_group([verified.get(t) for t in group], series[end], expected=n):
                    changes.append((asset, code, str(period), end, *series[end], str(period)))
                else:
                    rejected["higher_period_mismatch"] += 1
    return changes, dict(rejected)


def run(db, day, evidence, *, apply=False):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='market_snapshot_v2'").fetchone():
        raise ValueError("collector database required")
    with db:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        changes, rejected = plan(db, day, evidence)
        if apply:
            db.executemany("""INSERT INTO minute_bar(asset,code,period,dt,open,high,low,close,volume,
                volume_source,volume_unit,volume_mode,volume_period)
                VALUES(?,?,?,?,?,?,?,?,?,'sina_kline','手','per_bar',?)""", changes)
    return {"applied": apply, "rows": len(changes), "rejected_windows": rejected,
            "changes": dict(Counter(f"{a}/{p}m" for a, _, p, *_ in changes))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("day", type=date.fromisoformat)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true", help="Read-only profile and session coverage")
    mode.add_argument("--collect", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    uri = args.database.resolve(strict=True).as_uri() + ("?mode=rw" if args.apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=45)) as db:
        if args.audit:
            db.execute("BEGIN")
            result = audit_session(db, args.day)
        elif args.collect:
            result = collect(targets(db, args.day), args.folder, args.day)
        else:
            result = run(db, args.day, load(args.folder.resolve(strict=True), args.day), apply=args.apply)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
