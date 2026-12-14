"""Reproducible local benchmark for V2 indicators (synthetic baseline only).

Run: python scripts/benchmark_strategy_v2_indicators.py --symbols 100 --bars 500 --iterations 5
This measures compute/cache mechanics, not production market-data I/O.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import statistics
import time
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for import_root in (PROJECT_ROOT / "backend", PROJECT_ROOT):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

from backend.strategy_v2.indicators import Bar, IndicatorCache, IndicatorRequest, IndicatorService


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * p)))
    return ordered[index]


def make_request(symbol: str, bars_count: int) -> IndicatorRequest:
    start = datetime(2026, 1, 5, 9, 30, tzinfo=timezone.utc)
    bars = []
    close = 100.0
    for i in range(bars_count):
        close += ((i % 11) - 5) * 0.035
        bars.append(Bar(start + timedelta(minutes=5 * i), close - 0.03,
                        close + 0.25, close - 0.22, close, 10000.0 + i * 17))
    return IndicatorRequest(symbol, "CB", "5m", tuple(bars), bars[-1].timestamp,
                            "synthetic-benchmark", "synthetic-v1", "raw")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", type=int, default=100)
    parser.add_argument("--bars", type=int, default=500)
    parser.add_argument("--iterations", type=int, default=5)
    args = parser.parse_args()
    if min(args.symbols, args.bars, args.iterations) < 1:
        parser.error("all parameters must be positive")
    requests = [make_request(f"CB{i:06d}", args.bars) for i in range(args.symbols)]
    service = IndicatorService()
    cache = IndicatorCache(service, max_entries=max(512, args.symbols * 2))
    cold, warm, batch = [], [], []
    for _ in range(args.iterations):
        started = time.perf_counter()
        for request in requests:
            service.calculate(request)
        cold.append((time.perf_counter() - started) * 1000 / args.symbols)
        started = time.perf_counter()
        for request in requests:
            cache.calculate(request)
        batch.append((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        for request in requests:
            cache.calculate(request)
        warm.append((time.perf_counter() - started) * 1000 / args.symbols)
    print(json.dumps({
        "dataset": "synthetic_only",
        "symbols": args.symbols, "bars_per_symbol": args.bars,
        "iterations": args.iterations,
        "cold_compute_ms_per_symbol": {"p50": statistics.median(cold), "p95": percentile(cold, .95), "p99": percentile(cold, .99)},
        "cold_cache_batch_ms": {"p50": statistics.median(batch), "p95": percentile(batch, .95), "p99": percentile(batch, .99)},
        "warm_cache_ms_per_symbol": {"p50": statistics.median(warm), "p95": percentile(warm, .95), "p99": percentile(warm, .99)},
        "cache": cache.info(),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
