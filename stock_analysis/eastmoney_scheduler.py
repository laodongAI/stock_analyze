# -*- coding: utf-8 -*-
"""东财行情请求的进程级调度器。

所有业务入口共享同一组并发槽和请求间隔，避免多个后台任务各自限速、
叠加后仍形成请求峰值。此调度器只做客户端节流，不尝试绕过服务端访问控制。
"""
import math
import os
import threading
import time
from contextlib import contextmanager


class EastmoneyRequestScheduler:
    def __init__(self, max_concurrency: int = 2, min_interval: float = 0.12):
        self.max_concurrency = max(1, int(max_concurrency))
        self.min_interval = max(0.0, float(min_interval))
        # 全局共享并发槽，避免列表、K线两个任务组叠加突破总并发。
        self._slots = threading.BoundedSemaphore(self.max_concurrency)
        self._locks = {
            "eastmoney_list": threading.Lock(),
            "eastmoney_his": threading.Lock(),
        }
        self._next_at = {name: 0.0 for name in self._locks}

    @contextmanager
    def request(self, source: str):
        """获取并发槽，并按数据源维度平滑请求启动时间。"""
        lock = self._locks.get(source)
        if lock is None:
            yield
            return
        self._slots.acquire()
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
            self._slots.release()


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
