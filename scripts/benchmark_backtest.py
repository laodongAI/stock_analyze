#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在本机真实服务上测量全市场日线组合回测耗时与进程峰值 RSS。

示例：
  python scripts/benchmark_backtest.py --all-active --start-date 2024-01-01 --end-date 2026-11-18
  python scripts/benchmark_backtest.py --codes 110001,110002 --period daily
"""
from __future__ import annotations

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import threading
import time

import psutil
import requests


def main() -> int:
    parser = argparse.ArgumentParser(description="真实服务组合回测性能基准")
    parser.add_argument("--url", default="http://127.0.0.1:5173")
    parser.add_argument("--all-active", action="store_true",
                        help="从本地完整档案池读取全部在市转债")
    parser.add_argument("--codes", default="", help="逗号分隔代码；与 --all-active 二选一")
    parser.add_argument("--period", default="daily",
                        choices=["daily", "weekly", "1", "5", "15", "30", "60"])
    parser.add_argument("--start-date", default="")
    parser.add_argument("--end-date", default="")
    parser.add_argument("--cash", type=float, default=100000)
    parser.add_argument("--max-positions", type=int, default=5)
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    if args.all_active == bool(args.codes.strip()):
        parser.error("必须且只能指定 --all-active 或 --codes")
    session = requests.Session()
    base = args.url.rstrip("/")
    bootstrap = session.get(base + "/api/auth/bootstrap", timeout=15)
    bootstrap.raise_for_status()

    if args.all_active:
        response = session.get(base + "/api/backtest/universe/codes",
                               params={"status": "active"}, timeout=30)
        response.raise_for_status()
        codes = response.json().get("codes", [])
    else:
        codes = list(dict.fromkeys(
            item.strip() for item in args.codes.replace("，", ",").split(",")
            if item.strip()
        ))
    if len(codes) < 2:
        raise SystemExit(f"有效标的不足2只：{len(codes)}")
    if len(codes) > (1000 if args.period in ("daily", "weekly") else 20):
        raise SystemExit(f"标的数量 {len(codes)} 超过该周期上限")

    perf = session.get(base + "/api/ops/performance", timeout=20)
    perf.raise_for_status()
    process_info = perf.json().get("process", {})
    pid = int(process_info.get("pid") or 0)
    process = psutil.Process(pid) if pid else None
    before_rss = process.memory_info().rss / 1024 / 1024 if process else None
    peak_rss = [before_rss or 0.0]
    stop = threading.Event()

    payload = {
        "codes": codes, "period": args.period, "cash": args.cash,
        "max_positions": args.max_positions,
        "market_mode": "any", "entry_mode": "breakout",
    }
    if args.start_date:
        payload["start_date"] = args.start_date
    if args.end_date:
        payload["end_date"] = args.end_date

    result_holder: dict = {}
    def run_request():
        try:
            result_holder["response"] = session.post(
                base + "/api/backtest_portfolio", json=payload, timeout=3600
            )
        except Exception as exc:
            result_holder["error"] = repr(exc)
        finally:
            stop.set()

    def sample_memory():
        while not stop.wait(0.1):
            if process:
                try:
                    peak_rss[0] = max(peak_rss[0], process.memory_info().rss / 1024 / 1024)
                except psutil.Error:
                    pass

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=2) as executor:
        request_future = executor.submit(run_request)
        sample_future = executor.submit(sample_memory)
        request_future.result()
        stop.set()
        sample_future.result()
    elapsed = round(time.perf_counter() - started, 3)
    if "error" in result_holder:
        raise SystemExit(result_holder["error"])
    response = result_holder["response"]
    data = response.json()
    if not response.ok or data.get("ok") is False or data.get("error"):
        raise SystemExit(json.dumps(data, ensure_ascii=False, indent=2))
    if process:
        try:
            peak_rss[0] = max(peak_rss[0], process.memory_info().rss / 1024 / 1024)
        except psutil.Error:
            pass

    report = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "base_url": base, "period": args.period,
        "requested_codes": len(codes), "start_date": args.start_date or None,
        "end_date": args.end_date or None, "elapsed_seconds": elapsed,
        "server_pid": pid or None, "rss_before_mb": round(before_rss, 1) if before_rss else None,
        "rss_peak_sampled_mb": round(peak_rss[0], 1),
        "rss_delta_peak_mb": round(peak_rss[0] - before_rss, 1) if before_rss else None,
        "loaded_codes": data.get("loaded_codes"),
        "total_bars": data.get("total_bars"),
        "skipped_count": len(data.get("skipped", [])),
        "skipped_details": data.get("skipped_details", []),
        "metrics": data.get("metrics"),
        "account": data.get("account"),
    }
    output = Path(args.output) if args.output else (
        Path("logs") / ("backtest-benchmark-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n性能报告已保存：{output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
