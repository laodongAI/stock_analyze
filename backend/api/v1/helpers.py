# -*- coding: utf-8 -*-
"""框架无关的请求层共享逻辑（从 Flask app.py 平移，Flask 与 FastAPI 双跑期共用）。

只放纯函数与常量，不 import 任何 Web 框架——Flask 旧版与 FastAPI 新版的
路由层都从这里取用，保证两套 API 行为完全一致（重构期间的双跑护栏）。
"""
import re
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from stock_analysis import opening
# 注：fetch_bond_daily 由调用方（backtest 路由）自行导入，此处只保留图表链路用到的两个抓取函数
from stock_analysis.bonds import fetch_index_daily, fetch_index_kline
from stock_analysis.config import BOND_DAILY_PARAMS, BOND_MINUTE_PARAMS
from stock_analysis.indicator_cache import get_indicators
from stock_analysis.performance import timed
from stock_analysis.signals import build_signals, market_filter

# 证券代码白名单：6 位数字。代码会进入缓存文件名与 akshare 查询，必须先校验再使用
_CODE_RE = re.compile(r"^\d{6}$")

QUAD_PERIODS = {"1", "5", "15", "30", "60", "daily", "weekly"}
# 四图返回的K线上限（按周期）：指标在全量数据上算好后只裁剪展示，兼顾准确性与响应体积
# 1分钟=当天（A股240根/日，留20根余量；1 分钟周期只看当日盘面）
QUAD_MAX_BARS = {"1": 260, "5": 900, "15": 50, "30": 50, "60": 50,
                 "daily": 50, "weekly": 800}
BARS_PER_YEAR_MIN = {"1": 240 * 252, "5": 48 * 252, "15": 16 * 252,
                     "30": 8 * 252, "60": 4 * 252}

# 共享图表抓取线程池（审计 B16）：池常驻、线程复用；daemon=True 随进程退出。
# 6 workers：quad 现在并行跑 info附加段+market+四图共 6 个 IO 作业（2026-11-17
# 点击切换提速——info 段曾串行在四图之前，首点新券多付 0.5~1.5s 归因网络等待）
chart_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="chart")


def code_error(code: str) -> str | None:
    """校验证券代码，返回面向用户的错误文案；合法返回 None。"""
    if not code:
        return "缺少证券代码"
    if not _CODE_RE.match(code):
        return "证券代码必须是6位数字"
    return None


def sig_params(period: str):
    """信号参数按周期选择：日/周线用日线参数，分钟线用分钟参数。"""
    return BOND_DAILY_PARAMS if period in ("daily", "weekly") else BOND_MINUTE_PARAMS


def index_states(period: str = "daily"):
    """大盘状态：日线 MACD 金叉 + 请求周期级别 MACD 动量（拐点过滤参考）。"""
    out = {}
    for code, key in [("000001", "sh_ok"), ("399006", "cyb_ok")]:
        try:
            df = fetch_index_daily(code)
            out[key] = bool(market_filter(df).iloc[-1])
        except Exception:
            out[key] = None
    try:
        from stock_analysis.signals import market_momentum as _mm
        sh15 = fetch_index_kline("000001", period if period in QUAD_PERIODS else "15")
        out["sh_mom"] = 1 if _mm(sh15).iloc[-1] > 0 else -1
    except Exception:
        out["sh_mom"] = None
    return out


@timed("chart.payload")
def _chart_timestamps_ms(values: pd.Series) -> list[int]:
    """把 K 线时间统一为 Asia/Shanghai 语义的 Unix 毫秒时间戳。"""
    parsed = pd.to_datetime(values)
    timezone = getattr(parsed.dt, "tz", None)
    parsed = parsed.dt.tz_localize("Asia/Shanghai") if timezone is None else parsed.dt.tz_convert("Asia/Shanghai")
    return (parsed.astype("int64") // 1_000_000).astype("int64").tolist()


def chart_payload(df: pd.DataFrame, with_marks=False, period=None, max_bars=800,
                  sig_params_=None, mkt_df: pd.DataFrame | None = None) -> dict:
    """K线图数据。指标/信号先在完整序列上计算（EMA/KDJ 预热正确），
    再裁剪尾部 max_bars 根返回：信号标记下标随裁剪同步偏移，前端按可见窗口渲染。"""
    m, k, r = get_indicators(df, (sig_params_ or BOND_MINUTE_PARAMS).rsi_period)
    sig = build_signals(df, sig_params_ or BOND_MINUTE_PARAMS, index_min_df=mkt_df) if with_marks else None
    if len(df) > max_bars:
        df = df.iloc[-max_bars:].reset_index(drop=True)
        m = m.iloc[-max_bars:].reset_index(drop=True)
        k = k.iloc[-max_bars:].reset_index(drop=True)
        r = r.iloc[-max_bars:].reset_index(drop=True)
        if sig is not None:
            sig = sig.iloc[-max_bars:].reset_index(drop=True)
    time_col = "datetime" if "datetime" in df.columns else "date"
    times = df["datetime"].dt.strftime("%m-%d %H:%M").tolist() if "datetime" in df.columns \
        else df["date"].dt.strftime("%Y-%m-%d").tolist()
    timestamps = _chart_timestamps_ms(df[time_col])
    # 均价线（VWAP，分时用）：逐 bar 收盘价加权成交量，跨日重置
    vwap_series = pd.Series(dtype="float64")
    if "volume" in df.columns:
        pv = df["close"] * df["volume"].fillna(0)
        day_groups = df["date"] if "date" in df.columns else pd.Series(0, index=df.index)
        vwap_series = (pv.groupby(day_groups).cumsum()
                       / df["volume"].fillna(0).groupby(day_groups).cumsum()
                       .replace(0, np.nan))
    ma5 = df["close"].rolling(5, min_periods=1).mean().round(4)
    ma10 = df["close"].rolling(10, min_periods=1).mean().round(4)
    ma20 = df["close"].rolling(20, min_periods=1).mean().round(4)
    payload = {"times": times, "timestamps": timestamps,
               "ohlc": df[["open", "close", "low", "high"]].values.tolist(),
               "volume": df["volume"].tolist(),
               "macd": {c: m[c].round(4).tolist() for c in ["dif", "dea", "hist"]},
               "rsi": [None if pd.isna(v) else round(float(v), 1) for v in r.tolist()],
               "kdj": {c: k[c].round(2).tolist() for c in ["k", "d", "j"]},
               "kdj_last": [round(float(k[c].iloc[-1]), 2) for c in ["k", "d", "j"]],
               "ma": {n: [None if pd.isna(v) else round(float(v), 4) for v in s.tolist()]
                      for n, s in [("ma5", ma5), ("ma10", ma10), ("ma20", ma20)]},
               "vwap": [None if (pd.isna(v) or v <= 0) else round(float(v), 4)
                        for v in vwap_series.tolist()]}
    if with_marks:
        marks = []
        for i, row in sig.iterrows():
            for cond, typ, text in [("turn_up", "turn_up", "底部拐点"), ("turn_dn", "turn_dn", "高位拐点"),
                                    ("entry", "entry", "买入信号"), ("bottom", "bottom", "筑底"),
                                    ("stag_bull", "stag_bull", "滞跌背离"), ("stag_bear", "stag_bear", "滞涨预警")]:
                if row[cond]:
                    marks.append({"i": int(i), "type": typ, "text": text})
                    break
        if period == "15" and "date" in df.columns:
            marked = {mk["i"] for mk in marks}
            for _, day in df.groupby("date"):
                oc = opening.opening_cross(day.reset_index(drop=True))
                if oc and int(day.index[oc[0]]) not in marked:
                    marks.append({"i": int(day.index[oc[0]]), "type": "open_cross", "text": "开盘上穿"})
        payload["marks"] = marks
    return payload


@timed("chart.tail")
def chart_tail(df: pd.DataFrame, cache_key: str | None = None) -> dict | None:
    """最后一根K线的增量数据（time 格式与 chart_payload 完全一致，前端按字符串比对）。

    ma/vwap 末值与 chart_payload 同口径（rolling 均值 / 当日累计成交均价），
    前端 10 秒增量刷新不必重算指标。"""
    if df is None or df.empty:
        return None
    import os
    if cache_key and os.environ.get("ENABLE_INCREMENTAL_CHART_INDICATORS", "0") == "1":
        from stock_analysis.incremental_indicators import get_incremental_indicators
        m, k, r = get_incremental_indicators(df, cache_key, BOND_MINUTE_PARAMS.rsi_period)
    else:
        m, k, r = get_indicators(df, BOND_MINUTE_PARAMS.rsi_period)
    has_time = "datetime" in df.columns
    tcol = "datetime" if has_time else "date"
    fmt = "%m-%d %H:%M" if has_time else "%Y-%m-%d"
    out = {"time": df[tcol].iloc[-1].strftime(fmt),
           "timestamp": _chart_timestamps_ms(df[tcol].iloc[-1:])[0],
           "ohlc": [float(df["open"].iloc[-1]), float(df["close"].iloc[-1]),
                    float(df["low"].iloc[-1]), float(df["high"].iloc[-1])],
           "volume": float(df["volume"].iloc[-1]),
           "macd": {c: round(float(m[c].iloc[-1]), 4) for c in ["dif", "dea", "hist"]},
           "rsi": None if pd.isna(r.iloc[-1]) else round(float(r.iloc[-1]), 1),
           "kdj_last": [round(float(k[c].iloc[-1]), 2) for c in ["k", "d", "j"]]}
    # MA 末值：尾部 n 根收盘均值（= rolling(n).iloc[-1]）
    for n in (5, 10, 20):
        if len(df) >= n:
            out[f"ma{n}"] = round(float(df["close"].iloc[-n:].mean()), 4)
    # VWAP 末值：最后一根所在交易日的累计成交均价（与 chart_payload 的跨日重置一致）
    if "date" in df.columns and "volume" in df.columns:
        day = df["date"].iloc[-1]
        d = df[df["date"] == day]
        pv = float((d["close"] * d["volume"].fillna(0)).sum())
        v = float(d["volume"].fillna(0).sum())
        out["vwap"] = round(pv / v, 4) if v > 0 else None
    return out
