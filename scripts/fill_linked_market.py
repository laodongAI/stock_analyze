"""Preview or insert missing bars using dated, locally collected evidence."""
import argparse
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from pathlib import Path
import sqlite3

from scripts.backfill_market_v2 import read_pairs, sessions, slots, verified
from scripts.collect_linked_market import targets


def rounded_pair(code, primary, secondary):
    """Compare integer Tencent lots to the precise Shenzhen lots, without truncation."""
    if not code.startswith("12") or not primary or not secondary:
        return False
    if not valid(primary) or not verified(code, secondary, secondary) or primary[:4] != secondary[:4]:
        return False
    vol = Decimal(str(secondary[4]))
    return (vol * 10 == (vol * 10).to_integral_value() and primary[4] > 0
            and vol.quantize(Decimal("1"), rounding=ROUND_HALF_UP) == primary[4])


def valid(bar):
    return (isinstance(bar, list) and len(bar) == 5 and all(math.isfinite(x) for x in bar)
            and 0 < bar[2] <= min(bar[0], bar[3]) <= max(bar[0], bar[3]) <= bar[1]
            and bar[4] >= 0)


def load_evidence(folder):
    result = {}
    for asset in ("stock", "sector"):
        with (folder / (asset + ".jsonl")).open(encoding="utf8") as stream:
            for line in stream:
                item = json.loads(line)
                if item.get("bars"):
                    key = tuple(item["key"])
                    if key[0] != asset or key in result:
                        raise ValueError("duplicate or mismatched evidence")
                    result[key] = item["bars"]
    return result


def plan(db, days, boards, evidence, pairs):
    daily, minutes, report = [], [], {}
    for day in days:
        date = day.isoformat()
        stats = report[date] = {}
        listed = {r[0] for r in db.execute(
            "SELECT code FROM bond_profile WHERE date(listing_date)<=date(?)", (date,))}
        for asset, code, secid, period in targets(db, [day], boards):
            if period != "101":
                continue
            summary = stats.setdefault(asset, {"targets": 0, "daily": 0, "minute": 0,
                                               "missing_daily": [], "missing_5m": {}, "conflict": []})
            summary["targets"] += 1
            current = db.execute("SELECT open,high,low,close,volume FROM daily_bar "
                                 "WHERE asset=? AND code=? AND date=?", (asset, code, date)).fetchone()
            if asset == "bond":
                pair = pairs.get(code, {})
                quote = pair.get("tencent", {}).get(date)
                other = pair.get("sina", {}).get(date)
                if current and (verified(code, quote, other) or rounded_pair(code, quote, other)):
                    if list(current[:4]) != quote[:4]:
                        summary["conflict"].append({"code": code, "field": "price"})
                    elif current[4] != quote[4]:
                        summary["conflict"].append({"code": code, "field": "volume"})
                elif not current:
                    if code in listed and rounded_pair(code, quote, other):
                        daily.append((asset, code, date, *quote))
                        summary["daily"] += 1
                    else:
                        summary["missing_daily"].append(code)
                continue
            bar = evidence.get((asset, code, secid, period), {}).get(date)
            if not valid(bar) or not bar[4]:
                if not current:
                    summary["missing_daily"].append(code)
                summary["missing_5m"][code] = len(set(slots(date, 5)) - {
                    r[0] for r in db.execute("SELECT dt FROM minute_bar WHERE asset=? AND code=? "
                                            "AND period='5' AND dt BETWEEN ? AND ?",
                                            (asset, code, date, date+" 15:00:00"))})
                continue
            if current and list(current[:4]) != bar[:4]:
                summary["conflict"].append(code)
                continue
            if not current:
                daily.append((asset, code, date, *bar))
                summary["daily"] += 1
            times = slots(date, 5)
            old = {r[0]: list(r[1:]) for r in db.execute(
                "SELECT dt,open,high,low,close,volume FROM minute_bar WHERE asset=? AND code=? "
                "AND period='5' AND dt BETWEEN ? AND ?", (asset, code, times[0], times[-1]))}
            gaps = [t for t in times if t not in old]
            if not gaps:
                continue
            data = evidence.get((asset, code, secid, "5"), {})
            merged = [old.get(t, data.get(t)) for t in times]
            if (not all(map(valid, merged)) or not any(b[4] for b in merged)
                    or any(b[1] > bar[1] + 0.011 or b[2] < bar[2] - 0.011 for b in merged)):
                summary["missing_5m"][code] = len(gaps)
                continue
            source = "sina_kline" if asset == "stock" else "eastmoney_push2his"
            minutes.extend((asset, code, t, *data[t], source) for t in gaps)
            summary["minute"] += len(gaps)
    return daily, minutes, report


def write(db, daily, minutes):
    db.executemany("INSERT INTO daily_bar(asset,code,date,open,high,low,close,volume) "
                   "VALUES(?,?,?,?,?,?,?,?)", daily)
    db.executemany("INSERT INTO minute_bar(asset,code,period,dt,open,high,low,close,volume,"
                   "volume_source,volume_unit,volume_mode,volume_period) "
                   "VALUES(?,?,'5',?,?,?,?,?,?,?,'手','per_bar','5')", minutes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    days = sessions(3)
    boards = json.loads((args.database.parent / "board_names.json").read_text(encoding="utf8"))["codes"]
    pairs = read_pairs(args.folder / "daily-pairs.jsonl")
    evidence = load_evidence(args.folder)
    mode = "rw" if args.apply else "ro"
    with closing(sqlite3.connect(args.database.resolve(strict=True).as_uri()+"?mode="+mode, uri=True)) as db:
        db.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='market_snapshot_v2'").fetchone():
            raise ValueError("collector database required")
        daily, minutes, report = plan(db, days, boards, evidence, pairs)
        if args.apply:
            write(db, daily, minutes)
            db.commit()
        print(json.dumps({"applied": args.apply, "daily": len(daily), "minutes": len(minutes),
                          "report": report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
