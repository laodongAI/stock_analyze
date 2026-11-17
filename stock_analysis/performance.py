# -*- coding: utf-8 -*-
"""轻量性能采样：记录后端分阶段耗时，使用有界内存窗口避免无限增长。"""
from __future__ import annotations

from collections import defaultdict, deque
from functools import wraps
import threading
import time
from typing import Any, Callable

_MAX_SAMPLES = 512
_LOCK = threading.Lock()
_SAMPLES: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=_MAX_SAMPLES))
_COUNTS: dict[str, int] = defaultdict(int)
_ERRORS: dict[str, int] = defaultdict(int)
_GAUGES: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=_MAX_SAMPLES))


def record_timing(name: str, elapsed_ms: float, *, error: bool = False) -> None:
    """记录一次耗时；name 必须使用低基数标签，不应拼接证券代码等动态值。"""
    key = str(name)[:120]
    with _LOCK:
        _SAMPLES[key].append(max(0.0, float(elapsed_ms)))
        _COUNTS[key] += 1
        if error:
            _ERRORS[key] += 1


def timed(name: str):
    """函数计时装饰器，异常原样抛出并计入错误次数。"""
    def decorate(fn: Callable):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            started = time.perf_counter()
            failed = False
            try:
                return fn(*args, **kwargs)
            except Exception:
                failed = True
                raise
            finally:
                record_timing(name, (time.perf_counter() - started) * 1000,
                              error=failed)
        return wrapped
    return decorate


def record_gauge(name: str, value: float) -> None:
    """记录内存等数值型观测量；与耗时指标分开统计。"""
    key = str(name)[:120]
    number = float(value)
    if not (number == number and abs(number) != float("inf")):
        return
    with _LOCK:
        _GAUGES[key].append(number)

def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int((len(ordered) - 1) * p)))
    return round(ordered[index], 2)


def performance_snapshot() -> dict[str, Any]:
    """返回近最多 512 次采样的统计；count/errors 为进程启动以来累计值。"""
    with _LOCK:
        rows = []
        for name, samples in _SAMPLES.items():
            values = list(samples)
            rows.append({
                "name": name,
                "count": _COUNTS[name],
                "sample_count": len(values),
                "errors": _ERRORS[name],
                "last_ms": round(values[-1], 2) if values else None,
                "avg_ms": round(sum(values) / len(values), 2) if values else None,
                "p50_ms": _percentile(values, 0.50),
                "p95_ms": _percentile(values, 0.95),
                "max_ms": round(max(values), 2) if values else None,
            })
    with _LOCK:
        gauges = []
        for name, samples in _GAUGES.items():
            values = list(samples)
            gauges.append({
                "name": name,
                "sample_count": len(values),
                "last_value": round(values[-1], 2) if values else None,
                "avg_value": round(sum(values) / len(values), 2) if values else None,
                "min_value": round(min(values), 2) if values else None,
                "max_value": round(max(values), 2) if values else None,
            })
    rows.sort(key=lambda item: (item["p95_ms"] or 0), reverse=True)
    return {"window_size": _MAX_SAMPLES, "metrics": rows, "gauges": gauges}


def reset_performance_metrics() -> None:
    """仅供隔离测试使用。"""
    with _LOCK:
        _SAMPLES.clear()
        _COUNTS.clear()
        _ERRORS.clear()
        _GAUGES.clear()
