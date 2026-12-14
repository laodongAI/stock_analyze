# -*- coding: utf-8 -*-
"""比较全量 pandas 指标与末根增量计算耗时。

示例：
  python scripts/benchmark_incremental_indicators.py --bars 500 1000 5000 --rounds 40

脚本使用合成行情，不访问网络、不读写正式行情数据库。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

BACKEND_ROOT = str(Path(__file__).resolve().parents[1] / "backend")
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

import numpy as np
import pandas as pd

from stock_analysis.incremental_indicators import (
    clear_incremental_indicator_cache,
    get_incremental_indicators,
)
from stock_analysis.indicators import kdj, macd, rsi


def _sample(count: int) -> pd.DataFrame:
    rng = np.random.default_rng(20261117 + count)
    close = 100 + np.cumsum(rng.normal(0, 0.25, count))
    spread = rng.uniform(0.03, 0.6, count)
    return pd.DataFrame({
        "high": close + spread,
        "low": close - spread,
        "close": close,
    })


def _full(df: pd.DataFrame):
    return macd(df["close"]), kdj(df), rsi(df["close"], 14)


def benchmark(count: int, rounds: int) -> dict:
    df = _sample(count)
    key = f"benchmark:{count}"
    clear_incremental_indicator_cache()
    get_incremental_indicators(df, key, 14)  # 初始全量预热

    full_ms = []
    incremental_ms = []
    for index in range(rounds):
        close = float(df["close"].iloc[-1]) + (0.002 if index % 2 else -0.002)
        df.loc[df.index[-1], "close"] = close
        df.loc[df.index[-1], "high"] = max(float(df["high"].iloc[-1]), close + 0.1)
        df.loc[df.index[-1], "low"] = min(float(df["low"].iloc[-1]), close - 0.1)

        started = time.perf_counter()
        expected = _full(df)
        full_ms.append((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        actual = get_incremental_indicators(df, key, 14)
        incremental_ms.append((time.perf_counter() - started) * 1000)

        for got, want in zip(actual, expected):
            if not np.allclose(
                np.asarray(got.iloc[-1], dtype=float),
                np.asarray(want.iloc[-1], dtype=float),
                rtol=1e-10, atol=1e-10, equal_nan=True,
            ):
                raise AssertionError(f"末根指标不一致：bars={count}, round={index}")

    full_median = statistics.median(full_ms)
    inc_median = statistics.median(incremental_ms)
    return {
        "bars": count,
        "rounds": rounds,
        "full_median_ms": round(full_median, 3),
        "incremental_median_ms": round(inc_median, 3),
        "speedup": round(full_median / inc_median, 2) if inc_median else None,
        "numeric_parity": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bars", nargs="+", type=int, default=[500, 1000, 5000])
    parser.add_argument("--rounds", type=int, default=40)
    args = parser.parse_args()
    results = [benchmark(max(30, n), max(5, args.rounds)) for n in args.bars]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
