# -*- coding: utf-8 -*-
"""东财行情请求的进程级调度器。

所有业务入口共享同一组并发槽和请求间隔，避免多个后台任务各自限速、
叠加后仍形成请求峰值。此调度器只做客户端节流，不尝试绕过服务端访问控制。
"""
import os
import threading
import time
from contextlib import contextmanager


class EastmoneyRequestScheduler:
    def __init__(self, max_concurrency: int = 2, min_interval: float = 0.12):
        self.max_concurrency = max(1, int(max_concurrency))
        self.min_interval = max(0.0, float(min_interval))
        self._slots = {
            "eastmoney_list": threading.BoundedSemaphore(self.max_concurrency),
            "eastmoney_his": threading.BoundedSemaphore(self.max_concurrency),
        }
        self._locks = {name: threading.Lock() for name in self._slots}
        self._next_at = {name: 0.0 for name in self._slots}

    @contextmanager
    def request(self, source: str):
        """获取并发槽，并按数据源维度平滑请求启动时间。"""
        semaphore = self._slots.get(source)
        if semaphore is None:
            yield
            return
        semaphore.acquire()
        try:
            with self._locks[source]:
                now = time.monotonic()
                start_at = max(now, self._next_at[source])
                self._next_at[source] = start_at + self.min_interval
            delay = start_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            yield
        finally:
            semaphore.release()


SCHEDULER = EastmoneyRequestScheduler(
    max_concurrency=int(os.environ.get("EASTMONEY_MAX_CONCURRENCY", "2")),
    min_interval=float(os.environ.get("EASTMONEY_MIN_INTERVAL", "0.12")),
)
