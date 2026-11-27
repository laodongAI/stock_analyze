# -*- coding: utf-8 -*-
"""东财行情请求的进程级调度器。

所有业务入口共享并发槽和请求间隔，并按 critical/normal/bulk 优先级排队。
该调度器只做客户端节流，不尝试绕过服务端访问控制。
"""
import math
import os
import threading
import time
from contextlib import contextmanager


class EastmoneyRequestScheduler:
    PRIORITY_ORDER = {"critical": 0, "normal": 1, "bulk": 2}

    def __init__(self, max_concurrency: int = 2, min_interval: float = 0.12):
        self.max_concurrency = max(1, int(max_concurrency))
        self.min_interval = max(0.0, float(min_interval))
        self._condition = threading.Condition()
        self._active = 0
        self._waiting = {name: 0 for name in self.PRIORITY_ORDER}
        self._locks = {
            "eastmoney_list": threading.Lock(),
            "eastmoney_his": threading.Lock(),
        }
        self._next_at = {name: 0.0 for name in self._locks}

    @contextmanager
    def request(self, source: str, priority: str = "normal"):
        """按优先级获取全局并发槽，再平滑同一接口组的请求启动时间。"""
        lock = self._locks.get(source)
        if lock is None:
            yield
            return
        rank = self.PRIORITY_ORDER.get(priority, self.PRIORITY_ORDER["normal"])
        name = next(key for key, value in self.PRIORITY_ORDER.items() if value == rank)
        with self._condition:
            self._waiting[name] += 1
            try:
                while (self._active >= self.max_concurrency
                       or any(self._waiting[higher] for higher, value in self.PRIORITY_ORDER.items()
                              if value < rank)):
                    self._condition.wait()
                self._waiting[name] -= 1
                self._active += 1
            except BaseException:
                self._waiting[name] -= 1
                self._condition.notify_all()
                raise
        try:
            with lock:
                now = time.monotonic()
                start_at = max(now, self._next_at[source])
                self._next_at[source] = start_at + self.min_interval
            delay = start_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            yield
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()


def _env_number(name: str, default: float, integer: bool = False):
    try:
        value = float(os.environ.get(name, str(default)))
        if not math.isfinite(value):
            return int(default) if integer else float(default)
        return max(1, int(value)) if integer else max(0.0, value)
    except (TypeError, ValueError):
        return int(default) if integer else float(default)


SCHEDULER = EastmoneyRequestScheduler(
    max_concurrency=_env_number("EASTMONEY_MAX_CONCURRENCY", 2, integer=True),
    min_interval=_env_number("EASTMONEY_MIN_INTERVAL", 0.12),
)
