"""Collect bounded linked-market evidence without touching either market database."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from scripts.backfill_market_v2 import effective_bond_stock_scope, sessions, sina
from stock_analysis.data import em_kline, stock_secid


def targets(db, days, boards):
    scope = effective_bond_stock_scope(days[0], connection=db)
    for name in sorted(set(scope["stock_industries"].values()) & boards.keys()):
        yield "sector", name, "90." + boards[name], "101"
        yield "sector", name, "90." + boards[name], "5"
    for code in scope["stock_codes"]:
        if code.startswith(("0", "3", "6")):
            yield "stock", code, stock_secid(code), "101"
            yield "stock", code, stock_secid(code), "5"
    for code in scope["bond_codes"]:
        if code.startswith(("11", "12")):
            yield "bond", code, ("1." if code.startswith("11") else "0.") + code, "101"


def collect(work, days, path):
    done = set()
    failed = set()
    if path.exists():
        with path.open(encoding="utf-8") as src:
            for line in src:
                row = json.loads(line)
                if row.get("bars"):
                    done.add(tuple(row["key"]))
                elif row.get("error") != "SourceCooldownError":
                    failed.add(tuple(row["key"]))
    errors = 0
    with path.open("a", encoding="utf-8") as out:
        for key in sorted(work, key=lambda key: key in failed):
            if key in done:
                continue
            asset, code, secid, period = key
            row = {"key": key}
            try:
                begin, end = days[-1].strftime("%Y%m%d"), days[0].strftime("%Y%m%d")
                if asset == "stock":
                    symbol = sina.stock_symbol(code)
                    frame = (sina.daily(symbol, "stock", bars=10) if period == "101"
                             else sina.minute_window("stock", symbol, 5, begin, end))
                    row["source"] = "sina_kline"
                else:
                    frame = em_kline(secid, period, "0", begin, end)
                    row["source"] = "eastmoney_push2his"
                field = "date" if period == "101" else "datetime"
                if frame.empty or frame[field].duplicated().any():
                    raise ValueError("missing or duplicate bars")
                row["bars"] = {
                    str(r.date.date() if period == "101" else r.datetime):
                    [float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)]
                    for r in frame.itertuples()
                }
                errors = 0
            except Exception as exc:
                row["error"] = type(exc).__name__
                errors += 1
            print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
            if row.get("error") == "SourceCooldownError":
                break
            if errors >= 6:
                break
            time.sleep(0.3 if asset == "stock" else 1.2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("asset", choices=["bond", "stock", "sector"])
    args = parser.parse_args()
    days = sessions(3)
    boards = json.loads((args.database.parent / "board_names.json").read_text(encoding="utf-8"))["codes"]
    with closing(sqlite3.connect(args.database.resolve(strict=True).as_uri()+"?mode=ro",uri=True)) as db:
        work = [key for key in targets(db, days, boards) if key[0] == args.asset]
    collect(work, days, args.output)
