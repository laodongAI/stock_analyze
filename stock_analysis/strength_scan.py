# -*- coding: utf-8 -*-
"""可转债开盘强势扫描：只使用本地已沉淀且时间已完成的 K 线。

该模块是研究候选池，不生成买入指令。默认在上海时间 09:45 后评估当日首根
15 分钟 Bar；开盘因子只使用首根 Bar，前两日因子只使用此前完整交易日。
所有读取均为有界 SQLite 查询，不触发逐券网络抓取。
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import store
from .data import resample_minute_from5
from .indicators import macd

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEIGHTS = {
    "opening": 0.25,
    "volume": 0.15,
    "prior_trend": 0.20,
    "macd": 0.15,
    "stock_link": 0.15,
    "market": 0.10,
}


def _bounded_score(value: float, low: float, high: float) -> float:
    if not np.isfinite(value):
        return float("nan")
    return float(np.clip((value - low) / (high - low) * 100.0, 0.0, 100.0))


def _day_return(day: pd.DataFrame) -> float | None:
    if day.empty:
        return None
    first = float(day.iloc[0]["open"])
    last = float(day.iloc[-1]["close"])
    return (last / first - 1.0) * 100.0 if first > 0 else None


def _opening_bar(day: pd.DataFrame) -> pd.Series | None:
    """返回结束时间为 09:45 的首根 15 分钟 Bar；不使用后续盘中 Bar。"""
    if day.empty:
        return None
    stamps = pd.to_datetime(day["datetime"])
    mask = (stamps.dt.hour == 9) & (stamps.dt.minute == 45)
    rows = day.loc[mask]
    return None if rows.empty else rows.iloc[0]


def score_bond_features(
    bond_bars: pd.DataFrame,
    stock_bars: pd.DataFrame | None = None,
    index_daily: pd.DataFrame | None = None,
    as_of: str | date | None = None,
) -> dict:
    """纯函数：为单只转债计算可解释分数，便于单元测试与历史回放。"""
    if bond_bars is None or bond_bars.empty:
        return {"eligible": False, "reason": "缺少转债15分钟K线", "score": None}
    bars = bond_bars.copy()
    bars["datetime"] = pd.to_datetime(bars["datetime"])
    bars["date"] = bars["datetime"].dt.date
    target = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
    target = target or max(bars["date"])
    bars = bars[bars["date"] <= target].sort_values("datetime").reset_index(drop=True)
    today = bars[bars["date"] == target].reset_index(drop=True)
    opening = _opening_bar(today)
    if opening is None:
        return {"eligible": False, "reason": "尚无当日09:45完成的首根15分钟Bar", "score": None}
    if float(opening["open"]) <= 0:
        return {"eligible": False, "reason": "开盘价无效", "score": None}

    previous_days = sorted(d for d in bars["date"].unique() if d < target)[-2:]
    prior = bars[bars["date"].isin(previous_days)].copy()
    daily_returns = []
    for _, day in prior.groupby("date", sort=True):
        ret = _day_return(day)
        if ret is not None:
            daily_returns.append(ret)
    prior_trend = float(np.mean(daily_returns)) if daily_returns else None

    history = bars[bars["date"] < target].tail(120)
    macd_score = None
    macd_hist = None
    if len(history) >= 35:
        hist = macd(history["close"].astype(float))["hist"]
        macd_hist = float(hist.iloc[-1])
        prev_hist = float(hist.iloc[-4]) if len(hist) >= 4 else macd_hist
        macd_score = _bounded_score((macd_hist - prev_hist) / max(abs(float(history["close"].iloc[-1])), 1e-9) * 1000,
                                    -0.8, 0.8)

    prior_first_volumes = []
    for _, day in bars[bars["date"].isin(previous_days)].groupby("date", sort=True):
        first = _opening_bar(day)
        if first is not None and float(first["volume"]) > 0:
            prior_first_volumes.append(float(first["volume"]))
    volume_ratio = None
    if prior_first_volumes:
        baseline = float(np.median(prior_first_volumes))
        if baseline > 0:
            volume_ratio = float(opening["volume"]) / baseline

    opening_ret = (float(opening["close"]) / float(opening["open"]) - 1) * 100
    opening_score = _bounded_score(opening_ret, -1.5, 2.5)
    volume_score = _bounded_score(volume_ratio, 0.5, 2.5) if volume_ratio is not None else None
    trend_score = _bounded_score(prior_trend, -4.0, 4.0) if prior_trend is not None else None

    stock_ret = None
    stock_link_score = None
    if stock_bars is not None and not stock_bars.empty:
        sb = stock_bars.copy()
        sb["datetime"] = pd.to_datetime(sb["datetime"])
        sb = sb[(sb["datetime"].dt.date == target)]
        stock_open = _opening_bar(sb)
        if stock_open is not None and float(stock_open["open"]) > 0:
            stock_ret = (float(stock_open["close"]) / float(stock_open["open"]) - 1) * 100
            # 正股涨幅越强越好；转债明显落后时不给满分。
            relative = stock_ret - opening_ret
            stock_link_score = _bounded_score(stock_ret * 0.6 + relative * 0.4, -2.0, 3.0)

    market_score = None
    market_label = "未知"
    if index_daily is not None and not index_daily.empty:
        ix = index_daily.copy()
        ix["date"] = pd.to_datetime(ix["date"]).dt.date
        ix = ix[ix["date"] < target].sort_values("date")
        if len(ix) >= 20:
            close = ix["close"].astype(float)
            ma20 = float(close.tail(20).mean())
            ret5 = float(close.iloc[-1] / close.iloc[-6] - 1) * 100 if len(close) >= 6 else 0
            market_score = _bounded_score((float(close.iloc[-1]) / ma20 - 1) * 100 + ret5 * 0.3,
                                          -2.0, 2.0)
            market_label = "偏强" if market_score >= 60 else "偏弱" if market_score <= 40 else "震荡"

    factor_values = {
        "opening": opening_score, "volume": volume_score,
        "prior_trend": trend_score, "macd": macd_score,
        "stock_link": stock_link_score, "market": market_score,
    }
    available_weight = sum(WEIGHTS[k] for k, v in factor_values.items() if v is not None and np.isfinite(v))
    coverage = available_weight
    if available_weight <= 0:
        return {"eligible": False, "reason": "有效因子不足", "score": None}
    weighted = sum(WEIGHTS[k] * float(v) for k, v in factor_values.items()
                   if v is not None and np.isfinite(v))
    raw_score = weighted / available_weight
    # 数据缺失显式折扣，避免缺少正股或历史数据的标的靠中性填充值上榜。
    final_score = raw_score * coverage
    reasons = []
    if opening_ret > 0.3:
        reasons.append("开盘首根15分钟收阳")
    if volume_ratio is not None and volume_ratio >= 1.3:
        reasons.append("开盘成交量高于前两日首根均量")
    if prior_trend is not None and prior_trend > 0:
        reasons.append("前两日走势偏强")
    if macd_score is not None and macd_score >= 60:
        reasons.append("MACD柱体动能改善")
    if stock_ret is not None and stock_ret > 0:
        reasons.append("正股开盘同步走强")
    if market_label == "偏弱":
        reasons.append("市场环境偏弱，注意降低仓位")
    return {
        "eligible": True, "score": round(final_score, 2),
        "raw_score": round(raw_score, 2), "data_coverage": round(coverage, 3),
        "factors": {k: (round(float(v), 2) if v is not None and np.isfinite(v) else None)
                    for k, v in factor_values.items()},
        "opening_return_pct": round(opening_ret, 3),
        "opening_volume_ratio": round(volume_ratio, 3) if volume_ratio is not None else None,
        "prior_two_day_returns_pct": [round(v, 3) for v in daily_returns],
        "macd_hist": round(macd_hist, 6) if macd_hist is not None else None,
        "stock_opening_return_pct": round(stock_ret, 3) if stock_ret is not None else None,
        "market": market_label, "reasons": reasons,
        "as_of": target.isoformat(),
        "signal_time": pd.Timestamp(opening["datetime"]).strftime("%Y-%m-%d %H:%M:%S"),
        "signal_rule": "只在当日09:45首根15分钟Bar完成后确认；不使用09:45之后的当日Bar",
    }


def _load_bars(asset: str, code: str, limit: int = 240) -> pd.DataFrame:
    rows = store.load_minute_page(asset, code, "15", limit=limit)
    if rows.empty:
        base = store.load_minute_page(asset, code, "5", limit=min(5000, limit * 3 + 30))
        if not base.empty:
            rows = resample_minute_from5(base, 15)
    return rows.tail(limit).reset_index(drop=True) if rows is not None else pd.DataFrame()


def data_readiness() -> dict:
    """读取本地覆盖率；不抓取网络、不装载全历史。"""
    conn = store.connect()
    universe = conn.execute(
        "SELECT COUNT(*), COUNT(stock_code) FROM universe WHERE stock_code IS NOT NULL AND stock_code!=''"
    ).fetchone()
    active_profiles = conn.execute(
        "SELECT COUNT(*), SUM(CASE WHEN stock_code IS NOT NULL AND stock_code!='' THEN 1 ELSE 0 END) "
        "FROM bond_profile WHERE status='active'"
    ).fetchone()
    def coverage(asset: str, period: str) -> dict:
        row = conn.execute(
            "SELECT COUNT(DISTINCT code), COUNT(*), MIN(dt), MAX(dt) FROM minute_bar WHERE asset=? AND period=?",
            (asset, period),
        ).fetchone()
        return {"codes": int(row[0] or 0), "bars": int(row[1] or 0),
                "first": row[2], "last": row[3]}
    daily = conn.execute(
        "SELECT COUNT(DISTINCT code), COUNT(*), MIN(date), MAX(date) FROM daily_bar WHERE asset='index'"
    ).fetchone()
    return {
        "universe": {"bonds": int(universe[0] or 0), "mapped": int(universe[1] or 0)},
        "active_profiles": {"bonds": int(active_profiles[0] or 0), "mapped": int(active_profiles[1] or 0)},
        "minute_15m": {"bond": coverage("bond", "15"), "stock": coverage("stock", "15")},
        "minute_5m": {"bond": coverage("bond", "5"), "stock": coverage("stock", "5")},
        "index_daily": {"codes": int(daily[0] or 0), "bars": int(daily[1] or 0),
                        "first": daily[2], "last": daily[3]},
        "note": "覆盖率仅统计本地已沉淀数据；扫描接口不会为每只转债触发网络抓取。",
    }


def scan_local_strength(top_n: int = 10, as_of: str | None = None) -> dict:
    """从本地数据生成候选排序；默认只扫描上海当前日期。"""
    top_n = max(1, min(int(top_n), 30))
    target = date.fromisoformat(as_of) if as_of else datetime.now(SHANGHAI).date()
    conn = store.connect()
    rows = conn.execute(
        "SELECT code,name,stock_code FROM universe ORDER BY code"
    ).fetchall()
    if not rows:
        rows = conn.execute(
            "SELECT code,name,stock_code FROM bond_profile WHERE status='active' ORDER BY code"
        ).fetchall()
    index_daily = store.load_daily_page("index", "000001", limit=260)
    scored, skipped = [], {}
    scanned = 0
    for code, name, stock_code in rows:
        code = str(code).zfill(6)
        bars = _load_bars("bond", code)
        if bars.empty:
            skipped["缺少转债15分钟数据"] = skipped.get("缺少转债15分钟数据", 0) + 1
            continue
        bars["date"] = pd.to_datetime(bars["datetime"]).dt.date
        if target not in set(bars["date"]):
            skipped["缺少目标日期行情"] = skipped.get("缺少目标日期行情", 0) + 1
            continue
        stock_bars = _load_bars("stock", str(stock_code).zfill(6)) if stock_code else pd.DataFrame()
        result = score_bond_features(bars, stock_bars, index_daily, target)
        scanned += 1
        if not result.get("eligible"):
            reason = result.get("reason") or "未满足扫描条件"
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        scored.append({
            "code": code, "name": name, "stock_code": stock_code,
            **result,
        })
    scored.sort(key=lambda item: (item["score"], item["data_coverage"]), reverse=True)
    return {
        "as_of": target.isoformat(), "top_n": top_n,
        "scanned": scanned, "candidate_count": len(scored),
        "eligible_count": min(top_n, len(scored)),
        "items": scored[:top_n], "skipped": skipped,
        "weights": WEIGHTS,
        "note": "研究观察池，不是买入信号。仅使用本地15分钟Bar；开盘因子仅取09:45首根Bar。缺失因子按可用权重重算并按覆盖率折扣。",
    }
