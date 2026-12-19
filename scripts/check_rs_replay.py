"""Read-only RS historical evidence and V2 execution comparison. No ledger writes."""
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from datetime import datetime
import argparse
import json
import math
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from backend.strategy_v2.application.execution_model import ExecutionRequest, NextBarExecutionModel, OrderSide
from backend.strategy_v2.application.serialization import canonical_json, content_hash
from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter

TABLES = ("rs_strategy_version", "rs_run_config", "rs_event", "rs_order", "rs_fill",
          "rs_trade", "rs_position", "rs_account", "rs_backtest", "rs_review", "rs_iteration")


def compare_history(source, archive, strategy, tables=TABLES):
    results = {}
    for name in tables:
        pk = [r[1] for r in source.execute(f"PRAGMA table_info({name})") if r[5]]
        if not pk:
            raise ValueError(f"no identity for {name}")

        def inventory(db):
            cur = db.execute(f"SELECT * FROM {name}")
            columns = [c[0] for c in cur.description]
            rows = [dict(zip(columns, row, strict=True)) for row in cur]
            return Counter((canonical_json({k: r[k] for k in pk}), content_hash(r)) for r in rows)

        original, saved = inventory(source), inventory(archive)
        records = Counter()
        damaged = 0
        for key, digest, payload in strategy.execute(
            "SELECT source_key,source_digest,payload_json FROM v1_history_records WHERE source_table=?", (name,)
        ):
            actual = content_hash(json.loads(payload))
            damaged += actual != digest
            records[key, actual] += 1
        results[name] = {"rows": original.total(), "archive_equal": original == saved,
                         "payload_equal": original == records and not damaged}
    return results


def stamp(value):
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))


def replay(source, market, adapter):
    source.row_factory = sqlite3.Row
    stream = defaultdict(list)
    checks = Counter()
    missing = Counter()
    for fill in source.execute("SELECT * FROM rs_fill ORDER BY bar_end,fill_id"):
        stream[json.loads(fill["detail_json"])["order_id"]].append(fill)
        checks["fills"] += 1
        price = fill["reference_price"] * (1.0005 if fill["side"] == "BUY" else 0.9995)
        checks["price_matches_5bps"] += math.isclose(price, fill["price"], abs_tol=1e-8)
        checks["fee_matches_0.5bps"] += math.isclose(
            fill["price"] * fill["quantity"] * 0.00005, fill["fee"], abs_tol=1e-8)
        bar = market.execute("SELECT open,close FROM minute_bar WHERE asset='bond' AND code=? "
                             "AND period='1' AND dt=?", (fill["code"], fill["bar_end"])).fetchone()
        if bar is None:
            missing[fill["day"]] += 1
        else:
            checks["bar_end_open_matches_reference"] += math.isclose(bar[0], fill["reference_price"])
            checks["bar_end_close_matches_reference"] += math.isclose(bar[1], fill["reference_price"])
            tick = market.execute(
                "SELECT trading_status,market_phase FROM market_tick WHERE code=? "
                "AND ts BETWEEN datetime(?, '-120 seconds') AND ? ORDER BY ts DESC LIMIT 1",
                (fill["code"], fill["bar_end"], fill["bar_end"]),
            ).fetchone()
            checks["no_recent_tick"] += tick is None
            checks["tick_missing_status_or_phase"] += tick is not None and not all(tick)
    model = NextBarExecutionModel()
    outcomes = Counter()
    rejection_counts = Counter()
    for order in source.execute("SELECT * FROM rs_order"):
        fills = stream.pop(order["order_id"], [])
        if not fills:
            outcomes["without_fills"] += 1
            continue
        signal = stamp(order["signal_at"])
        end = stamp(fills[-1]["bar_end"])
        bars = adapter.execution_bars(asset="bond", code=order["code"], timeframe="1m",
                                      start=signal, as_of=end)
        eligible = [b for b in bars if b.timestamp > signal]
        if not eligible or not {stamp(f["bar_end"]) for f in fills} <= {b.timestamp for b in eligible}:
            outcomes["missing_bar"] += 1
            continue
        request = ExecutionRequest(signal, OrderSide(order["side"]), order["quantity"])
        result = model.execute(request, eligible)
        rejection_counts.update(result.rejection_codes)
        for attr in ("status_trusted", "limits_trusted", "volume_trusted"):
            checks["orders_without_" + attr] += not any(getattr(b, attr) for b in eligible)
        match = len(result.fills) == len(fills) and all(
            a.timestamp == stamp(b["bar_end"]) and a.quantity == b["quantity"]
            and math.isclose(a.price, b["price"]) and math.isclose(a.fee, b["fee"])
            for a, b in zip(result.fills, fills))
        outcomes["equal" if match else result.status.value + "_different"] += 1
    return {"checks": dict(checks), "unlinked_orders": len(stream),
            "missing_reference_bars": dict(missing), "v2_order_outcomes": dict(outcomes),
            "orders_by_rejection_code": dict(rejection_counts),
            "scope": "V2 defaults through last recorded fill, original order signals only",
            "strategy_equivalence_proven": False, "execution_enabled": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--minute-label", choices=("open", "close"), default="open")
    parser.add_argument("--archive-only", action="store_true",
                        help="Use history_v2 without opening the rolling collector or claiming source parity")
    parser.add_argument("--market-snapshot", type=Path,
                        help="Pin replay to a separate V2 pre-retention snapshot")
    args = parser.parse_args()
    folder = args.folder.resolve(strict=True)
    with ExitStack() as stack:
        def connect(name):
            db = stack.enter_context(closing(sqlite3.connect((folder / name).as_uri()+"?mode=ro", uri=True)))
            db.execute("BEGIN")
            return db
        archive = connect("history_v2.db")
        source = archive if args.archive_only else connect("store.db")
        history = compare_history(source, archive, connect("strategy_v2.db"))
        if args.archive_only:
            for result in history.values():
                result["archive_equal"] = None
            if not all(result["payload_equal"] for result in history.values()):
                raise ValueError("archive does not match migrated records")
        path = (args.market_snapshot or folder / "market_v2.db").resolve(strict=True)
        market = connect(path)
        version = market.execute("PRAGMA data_version").fetchone()
        if args.market_snapshot and not market.execute(
                "SELECT 1 FROM market_snapshot_v2 WHERE source_table='minute_bar'").fetchone():
            raise ValueError("missing V2 minute inventory")
        adapter = V1SQLiteMarketDataAdapter(str(path), minute_label=args.minute_label)
        report = replay(source, market, adapter)
        market.rollback()
        if market.execute("PRAGMA data_version").fetchone() != version:
            raise ValueError("market changed during replay")
        print(json.dumps({"history": history, "minute_label": args.minute_label,
                          "archive_only": args.archive_only, "market_file": path.name, **report}, indent=2))


if __name__ == "__main__":
    main()
