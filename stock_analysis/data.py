"""akshare（东方财富接口）数据抓取 + 本地 CSV 缓存。"""
import os
import time

import akshare as ak
import pandas as pd
import requests

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data_cache")


class _CodeIdMap(dict):
    """东财 clist 接口分页上限收紧后 akshare 拿不全代码表，按代码前缀推断市场。"""
    def __missing__(self, symbol):
        return 1 if symbol.startswith(("6", "9", "5")) else 0


def _patch_code_id_map():
    import akshare.stock_feature.stock_hist_em as em
    em.code_id_map_em = lambda: _CodeIdMap()
    import akshare.stock.stock_ask_bid_em as ab
    ab.__dict__["__code_id_map_em"] = lambda: _CodeIdMap()
    import akshare.stock.stock_info_em as info
    info.code_id_map_em = lambda: _CodeIdMap()


_patch_code_id_map()

_RENAME = {"日期": "date", "时间": "datetime", "开盘": "open", "收盘": "close",
           "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount"}


def _normalize(df: pd.DataFrame, time_col: str) -> pd.DataFrame:
    df = df.rename(columns=_RENAME)
    if time_col not in df.columns:
        # 接口改版/返回空数据时给出可诊断的错误，而不是裸 KeyError
        raise ValueError(f"数据源返回异常：期望列 {time_col}，实际列 {list(df.columns)[:10]}")
    cols = [c for c in ["date", "datetime", "open", "close", "high", "low", "volume"] if c in df.columns]
    df = df[cols].copy()
    df[time_col] = pd.to_datetime(df[time_col])
    for c in ["open", "close", "high", "low", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna().sort_values(time_col).reset_index(drop=True)
    return df


def em_kline(secid: str, klt: str, fq: str = "1") -> pd.DataFrame:
    """东财 push2his K线直连（全量历史）。klt: 101=日 102=周；fq: 1=前复权 0=不复权。"""
    r = _retry(lambda: requests.get("https://push2his.eastmoney.com/api/qt/stock/kline/get", params={
        "secid": secid, "ut": "fa5fd1943c7b386f172d6893dbfba10b",
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": klt, "fqt": fq, "beg": "0", "end": "20500000"}, timeout=15))
    klines = (r.json().get("data") or {}).get("klines") or []
    if not klines:
        raise ValueError(f"东财K线无数据：secid={secid} klt={klt}")
    time_col = "date" if klt in ("101", "102", "103") else "datetime"
    df = pd.DataFrame([k.split(",")[:6] for k in klines],
                      columns=[time_col, "open", "close", "high", "low", "volume"])
    return _normalize(df, time_col)


def _retry(fn, tries=3, wait=2):
    for i in range(tries):
        try:
            return fn()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(wait * (i + 1))


def fetch_daily(symbol: str, start: str, end: str, use_cache=True) -> pd.DataFrame:
    path = os.path.join(CACHE_DIR, f"daily_{symbol}_{start}_{end}.csv")
    if use_cache and os.path.exists(path):
        df = pd.read_csv(path, parse_dates=["date"])
        return df
    raw = _retry(lambda: ak.stock_zh_a_hist(symbol=symbol, period="daily",
                                            start_date=start, end_date=end, adjust="qfq"))
    df = _normalize(raw, "date")
    df.to_csv(path, index=False)
    return df


def fetch_minute(symbol: str, period: str = "15") -> pd.DataFrame:
    """东财分钟线：交易时段实时抓取并沉淀本地；非交易时段/失败读本地沉淀。"""
    from . import store

    def _fetch():
        local = store.load_minute("stock", symbol, period)
        if not store.is_trading_time() and len(local) and local["datetime"].max().date() >= store.last_trading_day():
            return local
        try:
            raw = _retry(lambda: ak.stock_zh_a_hist_min_em(symbol=symbol, period=period, adjust="qfq"))
            df = _normalize(raw, "datetime")
            df["date"] = df["datetime"].dt.normalize()
            store.merge_minute("stock", symbol, period, df)
            return store.load_minute("stock", symbol, period)
        except Exception:
            if len(local):
                return local
            raise
    return store.ttl(f"stock_min_{symbol}_{period}", 10, _fetch)


def fetch_index_daily(start: str, end: str, use_cache=True) -> pd.DataFrame:
    path = os.path.join(CACHE_DIR, f"index_sh000001_{start}_{end}.csv")
    if use_cache and os.path.exists(path):
        return pd.read_csv(path, parse_dates=["date"])
    raw = _retry(lambda: ak.stock_zh_index_daily(symbol="sh000001"))
    df = _normalize(raw, "date")
    df = df[(df["date"] >= pd.to_datetime(start)) & (df["date"] <= pd.to_datetime(end))]
    df = df.reset_index(drop=True)
    df.to_csv(path, index=False)
    return df


def fetch_stock_kline(symbol: str, period: str) -> pd.DataFrame:
    """正股K线统一入口（累计架构）：
    1/5分钟直抓沉淀；15/30/60 由累计5分钟重采样；daily 东财全量日线；
    weekly 由日线聚合（口径与本地沉淀一致）。"""
    if period in ("15", "30", "60"):
        return resample_minute_from5(fetch_minute(symbol, "5"), int(period))
    if period in ("daily", "weekly"):
        from .store import ttl as _ttl
        secid = ("1." if symbol.startswith(("6", "9", "5")) else "0.") + symbol
        daily = _ttl(f"stock_kl_{symbol}_daily", 60, lambda: em_kline(secid, "101"))
        if period == "daily":
            return daily
        return _ttl(f"stock_kl_{symbol}_weekly", 60, lambda: resample_weekly(daily))
    return fetch_minute(symbol, period)


def resample_minute_from5(df: pd.DataFrame, to_min: int) -> pd.DataFrame:
    """累计的5分钟K线 -> 15/30/60分钟（由基础周期推导，保证各周期同源同口径）。

    归属规则：按bar结束时间向上取整到目标周期边界分组（9:45/10:00/.../11:30、
    13:15/.../15:00），天然避开午休边界；个别缺根只影响该组聚合值，不错位。
    盘中最后一组不完整时仍输出（与实时行情"进行中的bar"语义一致）。
    """
    if df is None or df.empty:
        return df
    tmp = df[["open", "high", "low", "close", "volume"]].copy()
    tmp["datetime"] = ((df["datetime"] - pd.Timedelta(seconds=1)).dt.floor(f"{to_min}min")
                       + pd.Timedelta(minutes=to_min))
    out = (tmp.groupby("datetime", as_index=False)
              .agg(open=("open", "first"), high=("high", "max"),
                   low=("low", "min"), close=("close", "last"),
                   volume=("volume", "sum"))
              .sort_values("datetime").reset_index(drop=True))
    out["date"] = out["datetime"].dt.normalize()
    return out


def resample_weekly(df: pd.DataFrame) -> pd.DataFrame:
    """累计的日线 -> 周线（自然周聚合，标签取周内最后交易日）。"""
    if df is None or df.empty:
        return df
    tmp = df[["date", "open", "high", "low", "close", "volume"]].copy()
    tmp["_wk"] = df["date"] - pd.to_timedelta(df["date"].dt.dayofweek, unit="D")
    out = (tmp.groupby("_wk", as_index=False)
              .agg(date=("date", "max"), open=("open", "first"), high=("high", "max"),
                   low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
              .drop(columns="_wk")
              .sort_values("date").reset_index(drop=True))
    return out[["date", "open", "close", "high", "low", "volume"]]