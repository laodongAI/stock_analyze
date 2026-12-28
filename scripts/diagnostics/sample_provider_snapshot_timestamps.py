# -*- coding: utf-8 -*-
"""Read-only repeated sampling of Sina/Tencent snapshot timestamp fields.

Run from repository root:
  python scripts/diagnostics/sample_provider_snapshot_timestamps.py --code 113712 --rounds 3 --interval 30

This diagnostic intentionally records raw provider fields without assigning timezone
or claiming that either timestamp is an exchange event timestamp.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from infrastructure.market_data.providers import sina, tencent  # noqa: E402


SHANGHAI = ZoneInfo("Asia/Shanghai")


def clocks() -> dict:
    return {
        "local_shanghai": datetime.now(SHANGHAI).isoformat(timespec="milliseconds"),
        "utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
    }


def sample_sina(code: str) -> dict:
    symbol = sina.bond_symbol(code)
    started = clocks()
    raw = sina._get_text(sina._HQ_URL + symbol, decode="gbk")
    received = clocks()
    match = sina._HQ_LINE.search(raw)
    if not match:
        raise ValueError(f"Sina response did not contain quote line for {symbol}")
    fields = match.group("body").split(",")
    if len(fields) < 32:
        raise ValueError(f"Sina field count too small: {len(fields)}")
    return {
        "provider": "sina",
        "symbol": symbol,
        "request_started": started,
        "response_received": received,
        "field_count": len(fields),
        "timestamp_raw": {
            "date_field_30": fields[30] if len(fields) > 30 else None,
            "time_field_31": fields[31] if len(fields) > 31 else None,
            "field_32": fields[32] if len(fields) > 32 else None,
        },
        "quote_raw": {
            "name": fields[0],
            "price_field_3": fields[3],
            "volume_field_8": fields[8],
            "amount_field_9": fields[9],
        },
    }


def sample_tencent(code: str) -> dict:
    symbol = tencent.bond_symbol(code)
    started = clocks()
    raw = tencent._get(tencent._SNAP_URL + symbol, decode="gbk")
    received = clocks()
    match = tencent._SNAP_LINE.search(raw)
    if not match:
        raise ValueError(f"Tencent response did not contain quote line for {symbol}")
    fields = match.group("body").split("~")
    if len(fields) < 38:
        raise ValueError(f"Tencent field count too small: {len(fields)}")
    return {
        "provider": "tencent",
        "symbol": symbol,
        "request_started": started,
        "response_received": received,
        "field_count": len(fields),
        "timestamp_raw": {
            "field_30": fields[30] if len(fields) > 30 else None,
        },
        "quote_raw": {
            "name": fields[1],
            "price_field_3": fields[3],
            "volume_field_6": fields[6],
            "amount_field_37_10k_cny": fields[37],
            "change_pct_field_32": fields[32],
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code", default="113712", help="six-digit convertible-bond code")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--interval", type=float, default=30.0, help="seconds between rounds")
    args = parser.parse_args()

    code = str(args.code).strip()
    if len(code) != 6 or not code.isdigit():
        parser.error("--code must be exactly six digits")
    if args.rounds < 1 or args.rounds > 20:
        parser.error("--rounds must be between 1 and 20")
    if args.interval < 0 or args.interval > 3600:
        parser.error("--interval must be between 0 and 3600 seconds")

    print(json.dumps({
        "event": "sampling_started",
        "mode": "READ_ONLY",
        "code": code,
        "rounds": args.rounds,
        "interval_seconds": args.interval,
        "started": clocks(),
        "eastmoney": "NOT_RETRIED_IN_THIS_SCRIPT; prior sample failed with RemoteDisconnected",
        "timestamp_semantics": "RAW_ONLY_NOT_CLASSIFIED",
    }, ensure_ascii=False))

    for index in range(args.rounds):
        round_started = clocks()
        result = {"event": "sample_round", "round": index + 1, "round_started": round_started}
        for provider, fn in (("sina", sample_sina), ("tencent", sample_tencent)):
            try:
                result[provider] = {"status": "OK", "data": fn(code)}
            except Exception as exc:
                result[provider] = {
                    "status": "ERROR",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:500],
                    "failed_at": clocks(),
                }
        result["round_finished"] = clocks()
        print(json.dumps(result, ensure_ascii=False))
        if index + 1 < args.rounds:
            time.sleep(args.interval)

    print(json.dumps({
        "event": "sampling_finished",
        "finished": clocks(),
        "interpretation": "Do not assign exchange_ts from these fields until timezone, precision, update behavior and field semantics are independently verified.",
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
