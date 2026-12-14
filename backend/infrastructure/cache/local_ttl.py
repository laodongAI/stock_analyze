"""Process-local TTL and single-flight cache backed by the optional Redis adapter."""
from __future__ import annotations

import threading
import time

from infrastructure.cache import redis_cache as _cache

_ttl_cache: dict = {}
_ttl_lock = threading.Lock()
_inflight: dict = {}
GATE_TIMEOUT = 20.0

def ttl(key: str, seconds: float, fn, force: bool = False):
    """带过期的取数：L1 内存命中直接返回，否则调用 fn 取数并写回 L1 + L2(Redis)。

    参数:
        key: 缓存键名，需在全局唯一（如 bond_spot / comparison）。
        seconds: 过期秒数。
        fn: 无参取数函数，仅在缓存未命中时执行。
        force: True 时跳过 L1/Redis 读（必真实取数），但仍走单飞门闩并写穿两层缓存
               ——10 秒同步线程用它驱动全市场行情，普通读者继续吃缓存（stale-while-revalidate）。
    返回:
        fn 的返回值，或缓存中的值。
    异常:
        TimeoutError: 等待同 key 的并发取数超过 GATE_TIMEOUT（调用方可降级返回旧值）。
    """
    # 第一层：进程内缓存，避免任何序列化与网络开销
    now = time.time()
    if not force:
        with _ttl_lock:
            hit = _ttl_cache.get(key)
            if hit and now - hit[0] < seconds:
                return hit[1]
    with _ttl_lock:
        gate = _inflight.setdefault(key, threading.Lock())
    if not gate.acquire(timeout=GATE_TIMEOUT):
        # 同 key 并发只放一个进来；等锁超时说明持有者取数异常缓慢，快速失败而非挂死请求
        raise TimeoutError(f"缓存键 {key} 正在被其它请求刷新，等待 {GATE_TIMEOUT:.0f}s 超时")
    try:  # 等锁期间别人可能已回填
        if not force:
            with _ttl_lock:
                hit = _ttl_cache.get(key)
                if hit and time.time() - hit[0] < seconds:
                    return hit[1]
            # 第二层：Redis，仅在 L1 未命中时尝试（例如服务刚重启）
            cached = _cache.cache_get(key)
            if cached is not _cache.MISS:
                with _ttl_lock:
                    _ttl_cache[key] = (time.time(), cached)
                return cached
        # 两层都未命中：执行真实取数，并回写两层缓存（命中/回填不记日志：高频路径，避免刷屏）
        val = fn()
        with _ttl_lock:
            _ttl_cache[key] = (time.time(), val)
        _cache.cache_set(key, val, max(seconds, 1))
        return val
    finally:
        gate.release()


def ttl_get(key: str):
    """读取最近一次TTL缓存的值（不触发抓取，可能略过期）；无缓存返回None。

    参数:
        key: 缓存键名。
    返回:
        最近一次缓存值，或 None。
    """
    with _ttl_lock:
        hit = _ttl_cache.get(key)
    if hit:
        return hit[1]
    # L1 没有时，重启后可从 Redis 恢复上一次的结果
    cached = _cache.cache_get(key)
    return None if cached is _cache.MISS else cached


def ttl_age(key: str) -> float | None:
    """缓存值的年龄（秒，审计 B9）；无缓存返回 None。

    接口层可用它返回 as_of/stale_seconds，让前端区分「实时数据」与
    「上次成功抓取的陈旧数据」。
    """
    with _ttl_lock:
        hit = _ttl_cache.get(key)
        if hit:
            return round(time.time() - hit[0], 1)
    return None


def ttl_put(key: str, val, seconds: float = 60):
    """直接回写缓存（不过取数）：quad SWR 后台重建完成后的回写口，
    写 L1 + L2（与 ttl() 的回写路径同构）。"""
    with _ttl_lock:
        _ttl_cache[key] = (time.time(), val)
    _cache.cache_set(key, val, max(seconds, 1))



__all__ = ["ttl", "ttl_get", "ttl_age", "ttl_put", "GATE_TIMEOUT"]
