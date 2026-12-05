# -*- coding: utf-8 -*-
"""策略集测试用合成行情：5分钟Bar（结束时刻标签），含转债/正股/创业板指。"""
from __future__ import annotations

import numpy as np
import pandas as pd

# 5分钟Bar结束时刻：09:35..11:30 / 13:05..15:00，共48根
_MODS = [*range(9 * 60 + 35, 11 * 60 + 31, 5), *range(13 * 60 + 5, 15 * 60 + 1, 5)]
START = pd.Timestamp("2026-10-05")


def bar_times(days: int) -> list[pd.Timestamp]:
    out = []
    for day in pd.bdate_range(START, periods=days):
        out.extend(day + pd.Timedelta(minutes=m) for m in _MODS)
    return out


def make_bars(days: int = 12, seed: int = 1, start_price: float = 130.0, amp: float = 0.012,
              drift: float = 0.0, low_slot: int = 600, high_slot: int = 840,
              panic_day: int | None = None, volume_scale: float = 1.0) -> pd.DataFrame:
    """带日内形态的随机行情：low_slot/high_slot 控制日内低点/高点时刻（分钟）。"""
    rng = np.random.default_rng(seed)
    times = bar_times(days)
    rows = []
    price = start_price
    for n, stamp in enumerate(times):
        mod = stamp.hour * 60 + stamp.minute
        # 日内节律：围绕低点/高点各放一个正弦波，叠加小幅噪声
        shape = (-np.exp(-((mod - low_slot) / 45.0) ** 2) + np.exp(-((mod - high_slot) / 45.0) ** 2))
        ret = drift + amp * shape / 6 + rng.normal(0, amp / 14)
        if panic_day is not None and stamp.date() == pd.bdate_range(START, periods=days)[panic_day].date() \
                and 645 <= mod <= 660:
            ret -= 0.004  # 制造一段放量暴跌
        open_ = price
        close = price * (1 + ret)
        high = max(open_, close) * (1 + abs(rng.normal(0, amp / 40)))
        low = min(open_, close) * (1 - abs(rng.normal(0, amp / 40)))
        u_shape = 1.6 - 1.2 * np.sin(np.pi * (n % 48) / 48)          # 开收盘放量、中间缩量
        volume = float(rng.lognormal(7.5, 0.25) * u_shape)
        if panic_day is not None and stamp.date() == pd.bdate_range(START, periods=days)[panic_day].date() \
                and 645 <= mod <= 660:
            volume *= 3.0
        rows.append((stamp, open_, high, low, close, volume * float(volume_scale)))
        price = close
    return pd.DataFrame(rows, columns=["datetime", "open", "high", "low", "close", "volume"])


def make_market(days: int = 12, seed: int = 1, **kwargs) -> dict[str, pd.DataFrame]:
    return {
        "bond": make_bars(days, seed, start_price=130.0, **kwargs),
        "stock": make_bars(days, seed + 100, start_price=8.0, amp=0.02, **kwargs),
        "index": make_bars(days, seed + 200, start_price=2600.0, amp=0.006, **kwargs),
    }


META_5 = {"volume_source": "eastmoney_push2his", "volume_unit": "手", "volume_mode": "per_bar",
          "volume_period": "5"}
META_1 = {**META_5, "volume_period": "1"}


def normalize_volume(five: pd.DataFrame) -> pd.DataFrame:
    """成交量放大20倍并取500的整数倍：每分钟拆分后是100的整数倍，10%参与率在两种粒度下都不因取整失真。"""
    out = five.copy()
    out["volume"] = (out["volume"] * 20 // 500 + 1) * 500
    return out


def expand_to_1m(five: pd.DataFrame) -> pd.DataFrame:
    """把5分钟Bar拆成等量成交的5根1分钟Bar：开收盘线性插值，最高在首根、最低在末根。"""
    rows = []
    for bar in five.itertuples(index=False):
        step = (bar.close - bar.open) / 4
        volume = int(bar.volume // 5)
        for m in range(5):
            open_, close = bar.open + step * m, bar.open + step * (m + 1)
            rows.append((bar.datetime - pd.Timedelta(minutes=4 - m), open_, close,
                         bar.high if m == 0 else max(open_, close),
                         bar.low if m == 4 else min(open_, close), volume))
    out = pd.DataFrame(rows, columns=["datetime", "open", "close", "high", "low", "volume"])
    for key, value in META_1.items():
        out[key] = value
    return out


def make_code_data(codes=("110001",), days: int = 14, seed: int = 7, **kwargs):
    """多只券的回放数据集（CodeData）：转债/正股/创业板指合成行情，成交量已放大。"""
    from stock_analysis import strategy_set_rules as rs
    from stock_analysis.strategy_set_engine import CodeData
    kwargs.setdefault("volume_scale", 20.0)
    index = make_bars(days, seed + 200, start_price=2600.0, amp=0.006, **kwargs)
    out = {}
    for n, code in enumerate(codes):
        bond = make_bars(days, seed + n, start_price=130.0, **kwargs)
        stock = make_bars(days, seed + 100 + n, start_price=8.0, amp=0.02, **kwargs)
        out[code] = CodeData(code=code, frame=rs.build_decision_frame(bond, stock, index),
                             listing_date="2020-01-01", status="active", name=f"测试转债{code}",
                             stock_code=f"00000{n + 1}", volume_meta=META_5)
    return out
