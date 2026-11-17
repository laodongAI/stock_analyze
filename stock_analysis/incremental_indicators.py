# -*- coding: utf-8 -*-
"""按证券/周期维护的末根指标增量计算器。

仅在历史前缀指纹完全一致时复用上一轮状态；历史修订、回补、周期参数变化
均自动退回全量计算。进行中的最后一根 K 线可反复覆盖，不会把上一次临时值
错误地当成下一次 EMA/RSI/KDJ 的递推起点。
"""
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import threading

import numpy as np
import pandas as pd

from .indicators import kdj, macd, rsi
from .performance import timed

_MAX_KEYS = 96
_LOCK = threading.RLock()
_CACHE: OrderedDict[tuple[str, int], "_Snapshot"] = OrderedDict()
_KEY_LOCKS: dict[tuple[str, int], threading.Lock] = {}
_STATS = {"full": 0, "append": 0, "replace": 0, "hit": 0, "fallback": 0}


@dataclass
class _Snapshot:
    length: int
    full_digest: bytes
    prefix_digest: bytes
    macd_result: pd.DataFrame
    kdj_result: pd.DataFrame
    rsi_result: pd.Series
    ema_fast: np.ndarray
    ema_slow: np.ndarray
    dea: np.ndarray
    avg_gain: np.ndarray
    avg_loss: np.ndarray


def _digest(frame: pd.DataFrame) -> bytes:
    if frame.empty:
        raw = b""
    else:
        raw = pd.util.hash_pandas_object(
            frame.loc[:, ["high", "low", "close"]], index=False
        ).values.tobytes()
    return hashlib.blake2b(raw, digest_size=16).digest()


def _full(df: pd.DataFrame, period: int) -> _Snapshot:
    close = df["close"].astype(float)
    diff = close.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    down = (-diff.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    fast = close.ewm(span=12, adjust=False).mean()
    slow = close.ewm(span=26, adjust=False).mean()
    dif = fast - slow
    dea = dif.ewm(span=9, adjust=False).mean()
    m = pd.DataFrame({"dif": dif, "dea": dea, "hist": 2 * (dif - dea)}, index=df.index)
    k = kdj(df)
    r = rsi(close, period)
    return _Snapshot(
        length=len(df),
        full_digest=_digest(df),
        prefix_digest=_digest(df.iloc[:-1]),
        macd_result=m,
        kdj_result=k,
        rsi_result=r,
        ema_fast=fast.to_numpy(dtype=float),
        ema_slow=slow.to_numpy(dtype=float),
        dea=dea.to_numpy(dtype=float),
        avg_gain=up.to_numpy(dtype=float),
        avg_loss=down.to_numpy(dtype=float),
    )


def _step(df: pd.DataFrame, old: _Snapshot, period: int, append: bool) -> _Snapshot:
    length = len(df)
    idx = length - 1
    close = float(df["close"].iloc[idx])
    high = float(df["high"].iloc[idx])
    low = float(df["low"].iloc[idx])

    if append:
        base = old.length - 1
        previous = old.length - 1
    else:
        base = old.length - 1
        previous = old.length - 2

    fast = old.ema_fast.copy()
    slow = old.ema_slow.copy()
    dea = old.dea.copy()
    avg_gain = old.avg_gain.copy()
    avg_loss = old.avg_loss.copy()
    macd_values = old.macd_result.copy()
    kdj_values = old.kdj_result.copy()
    rsi_values = old.rsi_result.copy()

    if append:
        fast = np.append(fast, np.nan)
        slow = np.append(slow, np.nan)
        dea = np.append(dea, np.nan)
        avg_gain = np.append(avg_gain, np.nan)
        avg_loss = np.append(avg_loss, np.nan)
        new_index = df.index[idx]
        macd_values.loc[new_index] = [np.nan, np.nan, np.nan]
        kdj_values.loc[new_index] = [np.nan, np.nan, np.nan]
        rsi_values.loc[new_index] = np.nan

    if idx == 0:
        fast_value = slow_value = close
        dif_value = dea_value = 0.0
        gain_value = loss_value = np.nan
        rsi_value = 50.0
    else:
        prev_close = float(df["close"].iloc[idx - 1])
        fast_alpha = 2.0 / 13.0
        slow_alpha = 2.0 / 27.0
        signal_alpha = 2.0 / 10.0
        fast_value = fast[previous] + fast_alpha * (close - fast[previous])
        slow_value = slow[previous] + slow_alpha * (close - slow[previous])
        dif_value = fast_value - slow_value
        dea_value = dea[previous] + signal_alpha * (dif_value - dea[previous])

        change = close - prev_close
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        if idx == 1:
            gain_value, loss_value = gain, loss
        else:
            alpha = 1.0 / period
            gain_value = avg_gain[previous] + alpha * (gain - avg_gain[previous])
            loss_value = avg_loss[previous] + alpha * (loss - avg_loss[previous])
        rs = gain_value / loss_value if loss_value != 0 else np.nan
        rsi_value = 100.0 - 100.0 / (1.0 + rs) if np.isfinite(rs) else 50.0

    n = 9
    window_start = max(0, idx - n + 1)
    lows = df["low"].iloc[window_start:idx + 1].astype(float)
    highs = df["high"].iloc[window_start:idx + 1].astype(float)
    low_n = float(lows.min())
    high_n = float(highs.max())
    rsv = (close - low_n) / (high_n - low_n) * 100.0 if high_n != low_n else 50.0
    if idx == 0:
        k_value = d_value = rsv
    else:
        k_value = old.kdj_result["k"].iloc[previous] + (rsv - old.kdj_result["k"].iloc[previous]) / 3.0
        d_value = old.kdj_result["d"].iloc[previous] + (k_value - old.kdj_result["d"].iloc[previous]) / 3.0
    j_value = 3.0 * k_value - 2.0 * d_value

    fast[idx], slow[idx], dea[idx] = fast_value, slow_value, dea_value
    avg_gain[idx], avg_loss[idx] = gain_value, loss_value
    macd_values.loc[df.index[idx]] = [dif_value, dea_value, 2.0 * (dif_value - dea_value)]
    kdj_values.loc[df.index[idx]] = [k_value, d_value, j_value]
    rsi_values.loc[df.index[idx]] = rsi_value

    return _Snapshot(
        length=length,
        full_digest=_digest(df),
        prefix_digest=_digest(df.iloc[:-1]),
        macd_result=macd_values,
        kdj_result=kdj_values,
        rsi_result=rsi_values.rename("rsi"),
        ema_fast=fast,
        ema_slow=slow,
        dea=dea,
        avg_gain=avg_gain,
        avg_loss=avg_loss,
    )


@timed("indicator.incremental")
def get_incremental_indicators(
    df: pd.DataFrame, key: str, rsi_period: int = 14
) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
    """按 key 增量返回 MACD/KDJ/RSI；历史前缀不一致时安全全量回退。"""
    if df is None or df.empty:
        empty = pd.DataFrame(index=df.index if df is not None else None)
        return empty, empty.copy(), pd.Series(dtype=float, name="rsi")
    required = df.loc[:, ["high", "low", "close"]].to_numpy(dtype=float)
    if not np.isfinite(required).all():
        full = _full(df, max(1, int(rsi_period)))
        return full.macd_result, full.kdj_result, full.rsi_result
    period = max(1, int(rsi_period))
    cache_key = (str(key), period)
    full_digest = _digest(df)
    prefix_digest = _digest(df.iloc[:-1])

    with _LOCK:
        key_lock = _KEY_LOCKS.setdefault(cache_key, threading.Lock())
    with key_lock:
        with _LOCK:
            old = _CACHE.get(cache_key)
            same_index = bool(old is not None and old.macd_result.index.equals(df.index))
            append_index = bool(old is not None and old.macd_result.index.equals(df.index[:-1]))
            if old and same_index and old.length == len(df) and old.full_digest == full_digest:
                _CACHE.move_to_end(cache_key)
                _STATS["hit"] += 1
                return old.macd_result, old.kdj_result, old.rsi_result

        if old and same_index and old.length == len(df) and old.prefix_digest == prefix_digest:
            updated = _step(df, old, period, append=False)
            stat = "replace"
        elif old and append_index and old.length + 1 == len(df) and old.full_digest == prefix_digest:
            updated = _step(df, old, period, append=True)
            stat = "append"
        else:
            updated = _full(df, period)
            stat = "full"

        with _LOCK:
            _STATS[stat] += 1
            if stat == "full" and old:
                _STATS["fallback"] += 1
            _CACHE[cache_key] = updated
            _CACHE.move_to_end(cache_key)
            while len(_CACHE) > _MAX_KEYS:
                evicted, _ = _CACHE.popitem(last=False)
                lock = _KEY_LOCKS.get(evicted)
                if evicted != cache_key and evicted not in _CACHE and lock and not lock.locked():
                    _KEY_LOCKS.pop(evicted, None)
            return updated.macd_result, updated.kdj_result, updated.rsi_result


def incremental_indicator_info() -> dict:
    with _LOCK:
        return {"keys": len(_CACHE), "max_keys": _MAX_KEYS, **_STATS}


def clear_incremental_indicator_cache() -> None:
    with _LOCK:
        _CACHE.clear()
        for key in _STATS:
            _STATS[key] = 0
