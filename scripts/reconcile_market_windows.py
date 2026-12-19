"""Compare independently captured minute records. Preview by default, no replacement."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime
import json
import math
from pathlib import Path
import sqlite3

from scripts.backfill_market_v2 import slots, valid_group


def read_file(path, day, period):
    times = set(slots(day, period))
    if period == 1:
        times.add(f"{day} 09:30:00")
    rows = {}
    for raw in json.loads(path.read_text(encoding="utf8")):
        t = str(datetime.fromisoformat(raw["datetime"]))
        bar = tuple(raw[k] for k in ("open", "high", "low", "close", "volume"))
        if (t not in times or t in rows or not all(type(v) in (int, float) for v in bar)
                or not valid_group([bar], bar, expected=1)):
            raise ValueError(f"invalid or duplicate bar in {path.name}")
        rows[t] = bar
    return rows


def plan(db, folder, day):
    changes, reasons = [], Counter()
    grid = slots(day, 1)
    for path in sorted(folder.glob("tencent-*-*-5.json")):
        _, asset, code, _ = path.stem.split("-")
        if (asset not in ("stock", "bond") or not code.isascii() or len(code) != 6
                or not code.isdigit()):
            raise ValueError("invalid series identity")
        tencent = read_file(path, day, 5)
        if not tencent:
            reasons["empty_series"] += 1
            continue
        daily = db.execute("SELECT open,high,low,close,volume FROM daily_bar WHERE asset=? AND code=? AND date=?",
                           (asset, code, str(day))).fetchone()
        if not daily or not valid_group([daily], daily, expected=1) or daily[4] <= 0:
            reasons["no_daily"] += 1
            continue
        old = {(p, t): tuple(row) for p, t, *row in db.execute("""
            SELECT period,dt,open,high,low,close,volume,volume_source,volume_unit,volume_mode,volume_period
            FROM minute_bar WHERE asset=? AND code=? AND dt BETWEEN ? AND ?""",
            (asset, code, str(day), f"{day} 15:00:00"))}
        source = folder / f"sina-{asset}-{code}-5.json"
        sina = read_file(source, day, 5) if source.is_file() else {}
        # STAR quote volume may be shares. Require a full day and exact daily
        # reconciliation before comparing converted volumes with Sina lots.
        divisor = 1
        if asset == "stock" and code.startswith("688"):
            total = math.fsum(b[4] for b in tencent.values())
            if len(tencent) != 48 or not math.isclose(total / 100, daily[4], rel_tol=0, abs_tol=1e-6):
                reasons["unverified_stock_unit"] += 1
                continue
            divisor = 100
        one_path = folder / f"tencent-{asset}-{code}-1.json"
        one = read_file(one_path, day, 1) if asset == "bond" and one_path.is_file() else {}
        # The opening auction is included only in the volume check, never
        # published as a 09:30 bar or merged into a provider's 09:31 record.
        full_volume = (len(one) in (240, 241) and set(grid) <= one.keys()
                       and math.isclose(math.fsum(v[4] for v in one.values()), daily[4],
                                        abs_tol=1e-6, rel_tol=0))
        for i, end in enumerate(slots(day, 5)):
            if end not in tencent:
                continue
            bar = tencent[end]
            if not (daily[2] <= bar[2] <= bar[1] <= daily[1] and 0 < bar[4] / divisor <= daily[4]):
                reasons["outside_daily_or_zero"] += 1
                continue
            ref = old.get(("5", end))
            if ref is None:
                other = sina.get(end)
                if other and other[:4] == bar[:4] and math.isclose(
                        other[4], bar[4] / divisor, rel_tol=0, abs_tol=1e-6):
                    changes.append((asset, code, "5", end, *other, "sina_kline", "5"))
                else:
                    reasons["missing_or_conflicting_pair"] += 1
            elif full_volume:
                group = grid[i*5:i*5+5]
                if (ref != (*bar, "eastmoney_push2his", "手", "per_bar", "5")
                        or not valid_group([one[t] for t in group], bar, expected=5)
                        or any(("1", t) in old and old["1", t][:5] != one[t] for t in group)):
                    reasons["unverified_1m_window"] += 1
                    continue
                changes.extend((asset, code, "1", t, *one[t], "tencent_kline", "1")
                               for t in group if ("1", t) not in old)
    return changes, dict(reasons)


def run(db, folder, day, apply=False):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='market_snapshot_v2'").fetchone():
        raise ValueError("collector database required")
    with db:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        changes, rejected = plan(db, folder, day)
        if apply:
            db.executemany("""INSERT INTO minute_bar(asset,code,period,dt,open,high,low,close,volume,
                volume_source,volume_unit,volume_mode,volume_period) VALUES(?,?,?,?,?,?,?,?,?,?,'手','per_bar',?)""",
                           changes)
    return {"applied": apply, "rows": len(changes), "skips": rejected,
            "by_series": dict(Counter(f"{a}/{c}/{p}m" for a, c, p, *_ in changes))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    uri = args.database.resolve(strict=True).as_uri() + ("?mode=rw" if args.apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as connection:
        print(json.dumps(run(connection, args.folder.resolve(strict=True), args.day, args.apply), sort_keys=True))
