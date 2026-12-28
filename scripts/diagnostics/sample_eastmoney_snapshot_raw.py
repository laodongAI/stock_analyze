# -*- coding: utf-8 -*-
"""Read-only EastMoney raw quote-field sampler; does not change production parsing.

Run from repository root:
  python scripts/diagnostics/sample_eastmoney_snapshot_raw.py --code 113712
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from infrastructure.market_data.providers import eastmoney  # noqa: E402
from infrastructure.market_data.source_guard import EAST_LIST, NORMAL  # noqa: E402

SHANGHAI = ZoneInfo("Asia/Shanghai")


def clocks() -> dict:
    return {
        "local_shanghai": datetime.now(SHANGHAI).isoformat(timespec="milliseconds"),
        "utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code", default="113712")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--interval", type=float, default=30.0)
    args = parser.parse_args()
    if args.rounds < 1 or args.rounds > 20:
        parser.error("--rounds must be between 1 and 20")
    if args.interval < 1 or args.interval > 3600:
        parser.error("--interval must be between 1 and 3600 seconds")
    code = str(args.code).strip()
    if len(code) != 6 or not code.isdigit():
        parser.error("--code must be exactly six digits")

    market = "1" if code.startswith("11") else "0"
    secid = f"{market}.{code}"
    # Request ordinary quote fields plus a bounded range of candidate metadata fields.
    # Values are emitted raw; this script does not assign semantics to any fNN field.
    fields = [
        "f2", "f3", "f5", "f6", "f12", "f13", "f14", "f15", "f16", "f17", "f18",
        *[f"f{i}" for i in range(48, 61)],
        *[f"f{i}" for i in range(86, 91)],
        *[f"f{i}" for i in range(124, 151)],
    ]
    started = clocks()
    print(json.dumps({
        "event": "eastmoney_sampling_started",
        "mode": "READ_ONLY",
        "provider": "eastmoney",
        "endpoint": "/api/qt/ulist.np/get",
        "secid": secid,
        "started": started,
        "rounds": args.rounds,
        "interval_seconds": args.interval,
        "requested_fields": fields,
        "field_semantics": "RAW_ONLY_NOT_CLASSIFIED",
    }, ensure_ascii=False))

    for round_no in range(1, args.rounds + 1):
        try:
            payload = eastmoney.em_get_json(
                "/api/qt/ulist.np/get",
                {
                    "secids": secid,
                    "fields": ",".join(fields),
                    "ut": eastmoney.UT_LIST,
                    "fltt": "2",
                    "invt": "2",
                },
                hosts=eastmoney.EM_LIST_HOSTS,
                priority=NORMAL,
                source=EAST_LIST,
            )
            received = clocks()
            data = payload.get("data") or {}
            diff = data.get("diff") or []
            rows = list(diff.values()) if isinstance(diff, dict) else list(diff)
            print(json.dumps({
                "event": "eastmoney_response",
                "round": round_no,
                "status": "OK",
                "response_received": received,
                "top_level_keys": list(payload.keys()),
                "data_keys": list(data.keys()) if isinstance(data, dict) else None,
                "row_count": len(rows),
                "rows": rows,
            }, ensure_ascii=False, default=str))
        except Exception as exc:
            print(json.dumps({
                "event": "eastmoney_response",
                "round": round_no,
                "status": "ERROR",
                "failed_at": clocks(),
                "error_type": type(exc).__name__,
                "error": str(exc)[:1000],
            }, ensure_ascii=False))
        if round_no < args.rounds:
            time.sleep(args.interval)

    print(json.dumps({
        "event": "eastmoney_sampling_finished",
        "finished": clocks(),
        "interpretation": "Raw field values only. Do not treat any fNN field as exchange_ts without independent semantic and timezone verification.",
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
