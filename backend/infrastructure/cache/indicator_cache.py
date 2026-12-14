# -*- coding: utf-8 -*-
"""K线技术指标 LRU 缓存。

同一份 OHLC 数据会被全量图表接口与 10 秒尾部接口重复使用。
缓存键基于 high/low/close 的内容指纹，而不是 DataFrame 对象身份：
- 相同数据即使重新构造 DataFrame，也可复用指标结果；
- 当前 bar 的价格变化会改变指纹，不会返回过期指标；
- 缓存只保存只读指标结果，调用方不得原地修改返回值。
"""
from collections import OrderedDict
import hashlib
import threading

import pandas as pd

from domains.market.indicators import kdj, macd, rsi
from infrastructure.observability.performance import timed

_MAX_ENTRIES = 128
_CACHE: OrderedDict[tuple, tuple[pd.DataFrame, pd.DataFrame, pd.Series]] = OrderedDict()
_LOCK = threading.RLock()
_HITS = 0
_MISSES = 0


def _cache_key(df: pd.DataFrame, rsi_period: int) -> tuple:
    columns = ("high", "low", "close")
    frame = df.loc[:, list(columns)]
    hashed = pd.util.hash_pandas_object(frame, index=False).values
    digest = hashlib.blake2b(hashed.tobytes(), digest_size=16).digest()
    dtypes = tuple(str(frame[c].dtype) for c in columns)
    return (len(frame), dtypes, int(rsi_period), digest)


@timed("indicator.get")
def get_indicators(
    df: pd.DataFrame, rsi_period: int = 14
) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
    """返回 (MACD, KDJ, RSI)；相同 OHLC 指纹命中缓存。

    返回对象应视为只读。需要裁剪或变换时创建新的 Series/DataFrame。
    """
    global _HITS, _MISSES
    key = _cache_key(df, rsi_period)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            _HITS += 1
            return cached
        _MISSES += 1

    # 不在全局锁内计算：不同证券/周期的并发请求不应互相串行阻塞。
    result = (
        macd(df["close"]),
        kdj(df),
        rsi(df["close"], int(rsi_period)),
    )

    with _LOCK:
        # 另一个线程可能已完成同一指纹的计算，优先复用先到的缓存结果。
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached
        _CACHE[key] = result
        _CACHE.move_to_end(key)
        while len(_CACHE) > _MAX_ENTRIES:
            _CACHE.popitem(last=False)
    return result


def indicator_cache_info() -> dict:
    """供性能诊断与测试使用的缓存统计。"""
    with _LOCK:
        return {
            "size": len(_CACHE),
            "max_entries": _MAX_ENTRIES,
            "hits": _HITS,
            "misses": _MISSES,
        }


def clear_indicator_cache() -> None:
    """清空指标缓存与计数（测试/显式诊断使用）。"""
    global _HITS, _MISSES
    with _LOCK:
        _CACHE.clear()
        _HITS = 0
        _MISSES = 0
