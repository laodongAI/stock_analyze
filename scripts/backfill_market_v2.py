"""Audit completed sessions and insert verified bond daily and 5-minute gaps.

Collect daily and 5m evidence separately into a fresh local directory. Run
without flags for a preview, then --apply against the same collector database.
"""
import argparse
from contextlib import closing
from datetime import timedelta
import json
import math
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from stock_analysis import store
from stock_analysis.data_scope import effective_bond_stock_scope
from infrastructure.market_data.providers import sina, tencent


def sessions(count):
    if not store.refresh_trading_calendar():
        raise RuntimeError("exchange calendar unavailable")
    day = store.last_trading_day()
    result = []
    for _ in range(90):
        if store.is_trading_day(day):
            result.append(day)
            if len(result) == count:
                return result
        day -= timedelta(days=1)
    raise ValueError("insufficient calendar coverage")


def daily_quotes(provider, code):
    frame = provider.daily(provider.bond_symbol(code), "bond", bars=20)
    if frame["date"].duplicated().any():
        raise ValueError("duplicate quote date")
    return {r.date.date().isoformat(): (r.open, r.high, r.low, r.close, r.volume)
            for r in frame.itertuples()}


def verified(code, primary, secondary):
    if not primary or not secondary or len(primary) != 5 or len(secondary) != 5:
        return False
    if not all(math.isfinite(x) and x > 0 for x in (*primary, *secondary)):
        return False
    op, high, low, close, volume = primary
    if not low <= min(op, close) <= max(op, close) <= high:
        return False
    # The daily feed uses lots on Tencent. On Shanghai bonds the Sina daily
    # sample is in individual bonds, unlike its intraday series.
    factor = 10 if code.startswith("11") else 1
    return primary[:4] == secondary[:4] and math.isclose(
        volume * factor, secondary[4], rel_tol=0, abs_tol=0.00001)


def minutes(code, days):
    frame = sina.minute_window("bond", sina.bond_symbol(code), 5,
                               days[-1].strftime("%Y%m%d"), days[0].strftime("%Y%m%d"))
    if frame["datetime"].duplicated().any():
        raise ValueError("duplicate minute timestamp")
    return {str(r.datetime): (r.open, r.high, r.low, r.close, r.volume)
            for r in frame.itertuples()}


def collect(codes, output, days, minute=False):
    failures = 0
    with output.open("x", encoding="utf-8") as stream:
        for code in codes:
            try:
                row = {"code": code}
                if minute:
                    row["minutes"] = minutes(code, days)
                else:
                    row.update(tencent=daily_quotes(tencent, code), sina=daily_quotes(sina, code))
                failures = 0
            except Exception as exc:
                row = {"code": code, "error": type(exc).__name__}
                failures += 1
            print(json.dumps(row), file=stream, flush=True)
            if failures >= 5:
                break
            time.sleep(0.25)


def slots(day, period):
    return [f"{day} {m//60:02d}:{m%60:02d}:00"
            for start in (570, 780) for m in range(start + period, start + 121, period)]


def valid_group(bars, reference, *, expected=3):
    if reference is None or len(bars) != expected:
        return False
    for bar in bars:
        if not bar or len(bar) != 5 or not all(math.isfinite(x) for x in bar):
            return False
        op, high, low, close, volume = bar
        if not (0 < low <= min(op, close) <= max(op, close) <= high and volume >= 0):
            return False
    combined = (bars[0][0], max(b[1] for b in bars), min(b[2] for b in bars),
                bars[-1][3], sum(b[4] for b in bars))
    return all(y is not None and math.isclose(x, y, rel_tol=0, abs_tol=1e-6)
               for x, y in zip(combined, reference, strict=True))


def read_pairs(path):
    with path.open(encoding="utf-8") as stream:
        rows = {}
        for line in stream:
            row = json.loads(line)
            if row["code"] in rows:
                raise ValueError("duplicate evidence")
            rows[row["code"]] = row
        return rows


def audit(db, days, pairs, minute_rows):
    daily, minute, report = [], [], {}
    for day in days:
        scope = effective_bond_stock_scope(day, connection=db)
        date = day.isoformat()
        item = report[date] = {"active": scope["bond_count"], "stocks": scope["stock_count"],
                               "missing": {}, "review": {}, "existing_conflicts": [],
                               "excluded_from_minute_check": []}
        listed = {r[0] for r in db.execute(
            "SELECT code FROM bond_profile WHERE date(listing_date)<=date(?)", (date,))}
        present = set(db.execute("SELECT asset,code FROM daily_bar WHERE date=?", (date,)))
        for asset in ("stock", "bond"):
            item["missing"][asset + "_daily"] = [
                c for c in scope[asset + "_codes"] if (asset, c) not in present]
        expected = {p: slots(date, p) for p in (5, 15, 30)}
        for period in expected:
            item["missing"][str(period)] = {}
        for code in scope["bond_codes"]:
            if code not in listed or not code.startswith(("11", "12")):
                item["review"][code] = ["listing or market unconfirmed"]
                item["excluded_from_minute_check"].append(code)
                continue
            pair = pairs.get(code, {})
            a = pair.get("tencent", {}).get(date)
            b = pair.get("sina", {}).get(date)
            issues = []
            if ("bond", code) not in present:
                if verified(code, a, b):
                    daily.append((code, date, *a))
                else:
                    issues.append("daily not confirmed")
            elif verified(code, a, b):
                old = db.execute("SELECT open,high,low,close,volume FROM daily_bar "
                                 "WHERE asset='bond' AND code=? AND date=?", (code, date)).fetchone()
                if tuple(a) != old:
                    item["existing_conflicts"].append(code)
            data = {}
            for p, times in expected.items():
                rows = db.execute(
                    "SELECT dt,open,high,low,close,volume,volume_unit,volume_mode,volume_period "
                    "FROM minute_bar WHERE asset='bond' AND code=? AND period=? AND dt BETWEEN ? AND ?",
                    (code, str(p), times[0], times[-1]))
                data[p] = {stamp: values for stamp, *values in rows}
                missing = [t for t in times if t not in data[p]]
                if missing:
                    item["missing"][str(p)][code] = [t[11:16] for t in missing]
            fetched = minute_rows.get(code, {}).get("minutes", {})
            for i, end in enumerate(expected[15]):
                group = expected[5][i*3:i*3+3]
                gaps = [t for t in group if t not in data[5]]
                if not gaps:
                    continue
                ref = data[15].get(end)
                merged = [data[5][t][:5] if t in data[5] else fetched.get(t) for t in group]
                if (not ref or ref[5:] != ["手", "per_bar", "15"]
                        or not valid_group(merged, ref[:5])):
                    issues.append(end[11:16])
                    continue
                minute.extend((code, t, *fetched[t]) for t in gaps)
            if issues:
                item["review"][code] = issues
    return daily, minute, report


def insert_missing(db, daily, minute):
    db.executemany("INSERT INTO daily_bar(asset,code,date,open,high,low,close,volume) "
                   "VALUES('bond',?,?,?,?,?,?,?)", daily)
    db.executemany("INSERT INTO minute_bar(asset,code,period,dt,open,high,low,close,volume,"
                   "volume_source,volume_unit,volume_mode,volume_period) "
                   "VALUES('bond',?,'5',?,?,?,?,?,?,'sina_kline','手','per_bar','5')", minute)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--sessions", type=int, default=3, choices=range(1, 11))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--collect", choices=["daily", "5m"])
    action.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    days = sessions(args.sessions)
    path = args.database.resolve(strict=True)
    pair_file, minute_file = args.folder / "daily-pairs.jsonl", args.folder / "5m.jsonl"
    mode = "rw" if args.apply else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
        if args.collect:
            args.folder.mkdir(parents=True, exist_ok=True)
            scope = effective_bond_stock_scope(days[0], connection=db)
            codes = [c for c in scope["bond_codes"] if c.startswith(("11", "12"))]
            collect(codes, minute_file if args.collect == "5m" else pair_file, days, args.collect == "5m")
            return
        pairs, minutes = read_pairs(pair_file), read_pairs(minute_file)
        db.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='market_snapshot_v2'").fetchone():
            raise ValueError("run against the collector, not the replica")
        daily, minute, report = audit(db, days, pairs, minutes)
        if args.apply:
            insert_missing(db, daily, minute)
            db.commit()
        print(json.dumps({"apply": args.apply, "daily": len(daily), "minute": len(minute),
                          "sessions": report, "daily_keys": [x[:2] for x in daily],
                          "minute_keys": [x[:2] for x in minute]}))


if __name__ == "__main__":
    main()
