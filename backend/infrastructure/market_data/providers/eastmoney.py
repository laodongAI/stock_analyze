# -*- coding: utf-8 -*-
"""东方财富行情 Provider：协议、镜像、熔断、K线与快照解析。"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable

import pandas as pd

from infrastructure.observability.logging import get_logger
from infrastructure.market_data.source_guard import (
    EAST_HIS, EAST_LIST, NORMAL, SourceUnavailableError,
    after_request, before_request, block_source,
)

PROVIDER_NAME = "eastmoney"
MAX_BARS = 5000
QUOTE_CHUNK = 100

UT_LIST = "bd1d9ddb04089700cf9c27f6f7426281"
UT_TRENDS = "fa5fd1943c7b386f172d6893dbfba10b"
UT_KLINE = "7eea3edcaed734bea9cbfc24409ed989"
EM_HIS_HOSTS = ("push2his.eastmoney.com", "1.push2his.eastmoney.com",
                "7.push2his.eastmoney.com", "61.push2his.eastmoney.com")
EM_LIST_HOSTS = ("80.push2.eastmoney.com", "push2.eastmoney.com", "16.push2.eastmoney.com")
_EM_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
}
log = get_logger("eastmoney-provider")


class EastmoneyResponseError(RuntimeError):
    """东财 HTTP/JSON 业务响应异常；不等同于网络超时或 IP 封禁。"""

    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


def _source_for_hosts(hosts) -> str:
    return EAST_LIST if tuple(hosts) == tuple(EM_LIST_HOSTS) else EAST_HIS


def _retry_after_seconds(response) -> float | None:
    value = (getattr(response, "headers", {}) or {}).get("Retry-After")
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except (TypeError, ValueError):
        try:
            target = parsedate_to_datetime(value)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())
        except Exception:
            return None


def em_get_json(path: str, params: dict, hosts=EM_HIS_HOSTS, timeout: float = 15.0,
                priority: str = NORMAL, source: str | None = None) -> dict:
    """统一东财 HTTP 出口：请求调度、熔断、协议校验和同源镜像降级。"""
    from infrastructure.market_data.http_client import http_get
    from infrastructure.scheduler.eastmoney import SCHEDULER

    source = source or _source_for_hosts(hosts)
    last = None
    for host in hosts:
        before_request(source, priority)
        try:
            with SCHEDULER.request(source, priority):
                response = http_get(f"https://{host}{path}", params=params,
                                    headers=_EM_HEADERS, timeout=timeout)
            status = int(getattr(response, "status_code", 200))
            if status in (403, 418, 429):
                retry_after = _retry_after_seconds(response)
                error = EastmoneyResponseError(
                    f"东财返回HTTP {status}，停止同源镜像重试", status)
                after_request(source, error)
                block_source(source, retry_after or 90.0, str(error))
                raise error
            if 400 <= status < 500:
                error = EastmoneyResponseError(
                    f"东财返回HTTP {status}，检查接口路径/参数，不再尝试同源镜像", status)
                after_request(source, error)
                raise error
            response.raise_for_status()
            try:
                payload = response.json()
            except Exception as exc:
                error = EastmoneyResponseError(f"东财响应不是有效JSON：{exc}")
                after_request(source, error)
                raise error from exc
            if not isinstance(payload, dict):
                error = EastmoneyResponseError(
                    f"东财响应结构异常：期望JSON对象，实际 {type(payload).__name__}")
                after_request(source, error)
                raise error
            data_node = payload.get("data")
            if data_node is not None and not isinstance(data_node, dict):
                error = EastmoneyResponseError(
                    f"东财响应data字段结构异常：期望对象，实际 {type(data_node).__name__}")
                after_request(source, error)
                raise error
            rc = payload.get("rc")
            if rc not in (None, 0, "0"):
                error = EastmoneyResponseError(
                    f"东财业务响应失败 rc={rc}, rt={payload.get('rt')}, "
                    f"message={payload.get('message') or payload.get('msg') or payload.get('dsc')}")
                after_request(source, error)
                raise error
        except SourceUnavailableError:
            raise
        except EastmoneyResponseError:
            raise
        except Exception as exc:
            after_request(source, exc)
            last = exc
            log.debug("东财 %s%s 网络请求失败，尝试下一个镜像：%s", host, path, exc)
            continue
        after_request(source)
        return payload
    if last is not None:
        raise last
    raise EastmoneyResponseError("东财没有可用镜像节点")


def normalize_ohlc(frame: pd.DataFrame, time_col: str) -> pd.DataFrame:
    """Normalize EastMoney's wire-format OHLCV frame without importing legacy orchestration."""
    rename = {"日期": "date", "时间": "datetime", "开盘": "open", "收盘": "close",
              "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount"}
    frame = frame.rename(columns=rename)
    if time_col not in frame.columns:
        raise ValueError(f"数据源返回异常：期望列 {time_col}，实际列 {list(frame.columns)[:10]}")
    cols = [c for c in ("date", "datetime", "open", "close", "high", "low", "volume")
            if c in frame.columns]
    frame = frame[cols].copy()
    frame[time_col] = pd.to_datetime(frame[time_col])
    for column in ("open", "close", "high", "low", "volume"):
        if column in frame:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return (frame.dropna().sort_values(time_col)
            .drop_duplicates(time_col, keep="last").reset_index(drop=True))


def em_kline(secid: str, klt: str, fq: str = "1", beg: str = "0",
             end: str = "20500000", priority: str = NORMAL,
             get_json: Callable | None = None) -> pd.DataFrame:
    request_json = get_json or em_get_json
    payload = request_json("/api/qt/stock/kline/get", priority=priority, params={
        "secid": secid, "ut": UT_KLINE,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": klt, "fqt": fq, "beg": beg, "end": end})
    klines = (payload.get("data") or {}).get("klines") or []
    if not klines:
        raise ValueError(f"东财K线无数据：secid={secid} klt={klt} beg={beg} end={end}")
    time_col = "date" if klt in ("101", "102", "103") else "datetime"
    frame = pd.DataFrame([bar.split(",")[:6] for bar in klines],
                         columns=[time_col, "open", "close", "high", "low", "volume"])
    return normalize_ohlc(frame, time_col)


def em_trends(secid: str, ndays: int = 5, priority: str = NORMAL,
              get_json: Callable | None = None) -> pd.DataFrame:
    request_json = get_json or em_get_json
    payload = request_json("/api/qt/stock/trends2/get", priority=priority, params={
        "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "ut": UT_TRENDS, "iscr": "0", "ndays": str(ndays), "secid": secid})
    trends = (payload.get("data") or {}).get("trends") or []
    if not trends:
        raise ValueError(f"东财分时无数据：secid={secid}")
    frame = pd.DataFrame([bar.split(",")[:6] for bar in trends],
                         columns=["datetime", "open", "close", "high", "low", "volume"])
    return normalize_ohlc(frame, "datetime")


def _secid(symbol: str) -> str:
    text = str(symbol).lower()
    if text.startswith(("sh", "sz", "bj")):
        code = text[2:]
        market = "1" if text.startswith("sh") else "0"
    else:
        code = text
        market = "1" if code.startswith(("6", "9", "5", "11")) else "0"
    return f"{market}.{code}"


def stock_symbol(code: str) -> str:
    return ("sh" if str(code).startswith(("6", "9", "5")) else
            "bj" if str(code).startswith(("4", "8")) else "sz") + str(code)


def bond_symbol(code: str) -> str:
    return ("sh" if str(code).startswith("11") else "sz") + str(code)


def kline(symbol: str, scale: int = 5, count: int = 800,
          priority: str = NORMAL) -> pd.DataFrame:
    scale = int(scale)
    if scale == 1:
        frame = em_trends(_secid(symbol), priority=priority)
    else:
        klt = "101" if scale == 240 else str(scale)
        frame = em_kline(_secid(symbol), klt, beg="0", end="20500000", priority=priority)
        if scale == 240:
            frame = frame.rename(columns={"date": "datetime"})
    return frame.tail(max(1, min(int(count), MAX_BARS))).reset_index(drop=True)


def minute_window(asset: str, symbol: str, period_min: int, beg: str,
                  end: str = "20500000", priority: str = NORMAL) -> pd.DataFrame:
    if int(period_min) == 1:
        frame = em_trends(_secid(symbol), priority=priority)
        if beg != "0":
            frame = frame[frame["datetime"] >= pd.Timestamp(beg)]
        if end and end != "20500000":
            frame = frame[frame["datetime"] <= pd.Timestamp(end) + pd.Timedelta(days=1)]
        return frame.reset_index(drop=True)
    return em_kline(_secid(symbol), str(int(period_min)), beg=beg, end=end,
                   priority=priority)


def daily(symbol: str, asset: str = "stock", bars: int = 800,
          priority: str = NORMAL) -> pd.DataFrame:
    frame = em_kline(_secid(symbol), "101", beg="0", end="20500000", priority=priority)
    return frame.tail(max(1, min(int(bars), MAX_BARS))).reset_index(drop=True)


def quotes(symbols, priority: str = NORMAL) -> dict:
    symbols = [str(symbol) for symbol in dict.fromkeys(symbols) if symbol]
    requested = {_secid(symbol) for symbol in symbols}
    result: dict = {}
    fields = "f2,f3,f5,f6,f12,f14,f15,f16,f17,f18"
    for offset in range(0, len(symbols), QUOTE_CHUNK):
        chunk = symbols[offset:offset + QUOTE_CHUNK]
        secids = ",".join(_secid(symbol) for symbol in chunk)
        payload = em_get_json("/api/qt/ulist.np/get", {
            "secids": secids, "fields": fields, "ut": UT_LIST, "fltt": "2", "invt": "2",
        }, hosts=EM_LIST_HOSTS, priority=priority, source=EAST_LIST)
        diff = (payload.get("data") or {}).get("diff") or []
        rows = list(diff.values()) if isinstance(diff, dict) else diff
        for row in rows:
            try:
                code = str(row["f12"])
                market_id = str(row.get("f13"))
                if f"{'1' if market_id == '1' else '0'}.{code}" not in requested:
                    continue
                market = ("bj" if code.startswith(("4", "8")) else
                          "sh" if str(row.get("f13")) == "1" else "sz")
                price = float(row["f2"])
                previous = float(row.get("f18") or 0)
                if price <= 0:
                    price = previous
                if price <= 0:
                    continue
                result[market + code] = {
                    "name": str(row.get("f14") or ""), "price": price,
                    "prev_close": previous,
                    "chg_pct": float(row.get("f3") or 0),
                    "open": float(row.get("f17") or 0),
                    "high": float(row.get("f15") or 0),
                    "low": float(row.get("f16") or 0),
                    "volume": float(row.get("f5") or 0),
                    "amount": float(row.get("f6") or 0),
                    "pre_open": float(row.get("f2") or 0) <= 0,
                }
            except (KeyError, TypeError, ValueError):
                continue
    return result


def stock_quotes(codes, priority: str = NORMAL) -> dict:
    codes = {str(code) for code in codes}
    raw = quotes([stock_symbol(code) for code in codes], priority)
    keep = ("name", "price", "prev_close", "chg_pct")
    return {symbol[2:]: {key: quote[key] for key in keep}
            for symbol, quote in raw.items() if symbol[2:] in codes}


def bond_quotes(codes, priority: str = NORMAL) -> pd.DataFrame:
    codes = [str(code) for code in dict.fromkeys(codes) if code]
    columns = ["code", "name", "price", "chg_pct", "open", "high", "low", "volume", "amount"]
    if not codes:
        return pd.DataFrame(columns=columns)
    requested = set(codes)
    raw = quotes([bond_symbol(code) for code in codes], priority)
    rows = []
    for symbol, quote in raw.items():
        if symbol[2:] not in requested:
            continue
        rows.append({"code": symbol[2:], **{key: quote[key] for key in columns[1:]}})
    return pd.DataFrame(rows, columns=columns)


def index_quotes(symbols, priority: str = NORMAL) -> dict:
    raw = quotes(symbols, priority)
    return {symbol: {key: quote[key] for key in ("name", "price", "chg_pct")}
            for symbol, quote in raw.items()}


class EastMoneyProvider:
    PROVIDER_NAME = PROVIDER_NAME
    MAX_BARS = MAX_BARS
    stock_symbol = staticmethod(stock_symbol)
    bond_symbol = staticmethod(bond_symbol)
    kline = staticmethod(kline)
    minute_window = staticmethod(minute_window)
    daily = staticmethod(daily)
    quotes = staticmethod(quotes)
    stock_quotes = staticmethod(stock_quotes)
    bond_quotes = staticmethod(bond_quotes)
    index_quotes = staticmethod(index_quotes)


provider = EastMoneyProvider()

__all__ = [
    "EM_HIS_HOSTS", "EM_LIST_HOSTS", "UT_LIST", "UT_TRENDS", "UT_KLINE",
    "EastmoneyResponseError", "EastMoneyProvider", "provider", "em_get_json",
    "em_kline", "em_trends", "normalize_ohlc",
]
