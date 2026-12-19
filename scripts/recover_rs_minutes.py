"""Recover missing Sina 1m bars only where their full 5m OHLCV reconciles."""
import argparse
from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3
import time

from scripts.backfill_market_v2 import sina, slots, valid_group


def verified_minutes(db, code, day, rows, *, stock_refs=None):
    asset = "stock" if stock_refs is not None else "bond"
    times = slots(day, 1)
    bars = {}
    for row in rows:
        dt = datetime.fromisoformat(row["datetime"])
        stamp = str(dt)
        if stamp not in times or stamp in bars:
            raise ValueError("unexpected or duplicate timestamp")
        bars[stamp] = tuple(row[k] for k in ("open", "high", "low", "close", "volume"))
    existing = {r[0]: r[1:] for r in db.execute(
        """SELECT dt,open,high,low,close,volume,volume_unit,volume_mode,volume_period
           FROM minute_bar WHERE asset=? AND code=? AND period='1' AND dt BETWEEN ? AND ?""",
        (asset, code, times[0], times[-1]))}
    for i in range(0, len(times), 5):
        window = times[i:i+5]
        if not all(t in bars for t in window):
            continue
        if stock_refs is not None:
            # Legacy stock rows may lack volume metadata. Match their prices,
            # then validate the volume against a fresh, unit-labelled 5m series.
            ref = stock_refs.get(window[-1])
            old = db.execute("""SELECT open,high,low,close FROM minute_bar
                WHERE asset='stock' AND code=? AND period='5' AND dt=?""", (code, window[-1])).fetchone()
            if not ref or old != tuple(ref[:4]):
                continue
        else:
            ref = db.execute("""SELECT open,high,low,close,volume FROM minute_bar
                WHERE asset='bond' AND code=? AND period='5' AND dt=? AND volume_unit='手'
                AND volume_mode='per_bar' AND volume_period='5' AND volume_source='sina_kline'""",
                (code, window[-1])).fetchone()
        if not valid_group([bars[t] for t in window], ref, expected=5):
            continue
        if any(t in existing and existing[t] != (*bars[t], "手", "per_bar", "1") for t in window):
            continue
        for t in window:
            if t not in existing:
                yield (code, t, *bars[t])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--stock", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collect", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    day = args.day.isoformat()
    uri = args.database.resolve(strict=True).as_uri() + ("?mode=rw" if args.apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='market_snapshot_v2'").fetchone():
            raise ValueError("collector database required")
        codes = [r[0] for r in db.execute("SELECT DISTINCT code FROM rs_fill WHERE day=?", (day,))]
        asset = "stock" if args.stock else "bond"
        if args.stock:
            linked = set()
            for bond in codes:
                stocks = db.execute("""SELECT DISTINCT stock_code FROM market_tick
                    WHERE code=? AND ts BETWEEN ? AND ?""", (bond, day+" 09:30:00", day+" 15:00:00")).fetchall()
                if len(stocks) == 1 and stocks[0][0]:
                    linked.add(stocks[0][0])
            codes = sorted(linked)
        if not all(len(code) == 6 and code.isdigit() for code in codes):
            raise ValueError("invalid code")
        if args.collect:
            args.folder.mkdir(parents=True, exist_ok=True)
            for code in codes:
                key = args.day.strftime("%Y%m%d")
                symbol = sina.stock_symbol(code) if args.stock else sina.bond_symbol(code)
                for period in ([1, 5] if args.stock else [1]):
                    frame = sina.minute_window(asset, symbol, period, key, key)
                    frame.to_json(args.folder / f"{code}-{period}m.json", orient="records", date_format="iso")
                    time.sleep(0.6)
            return
        db.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
        changes = []
        for code in codes:
            rows = json.loads((args.folder / f"{code}-1m.json").read_text(encoding="utf8"))
            refs = None
            if args.stock:
                refs = {}
                for row in json.loads((args.folder / f"{code}-5m.json").read_text(encoding="utf8")):
                    stamp = str(datetime.fromisoformat(row["datetime"]))
                    if stamp in refs or stamp not in slots(day, 5):
                        raise ValueError("invalid 5m reference")
                    refs[stamp] = tuple(row[k] for k in ("open", "high", "low", "close", "volume"))
            changes.extend((asset, *item) for item in verified_minutes(db, code, day, rows, stock_refs=refs))
        if args.apply:
            db.executemany("""INSERT INTO minute_bar
                (asset,code,period,dt,open,high,low,close,volume,volume_source,volume_unit,volume_mode,volume_period)
                VALUES (?,?,'1',?,?,?,?,?,?,'sina_kline','手','per_bar','1')""", changes)
            db.commit()
        print(json.dumps({"applied": args.apply, "rows": len(changes), "codes": len({x[1] for x in changes})}))


if __name__ == "__main__":
    main()
