# -*- coding: utf-8 -*-
"""策略集监控视图聚合：总览、决策看板、对比表、成交流水。纯读操作，供 API 层调用。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from . import strategy_set_rules as rules

# 15分钟节点（连续竞价时段内的Bar结束时刻）
_NODES = [9 * 60 + 30 + 15 * k for k in range(1, 9)] + [13 * 60 + 15 * k for k in range(1, 9)]


def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def node_clock(now: datetime | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().node_clock(now)

def _sum_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    trades = sum(int(x.get("trades") or 0) for x in items)
    wins = sum(int(x.get("wins") or 0) for x in items)
    return {"trades": trades, "wins": wins, "pnl": round(sum(float(x.get("pnl") or 0) for x in items), 2),
            "fees": round(sum(float(x.get("fees") or 0) for x in items), 2),
            "win_rate": round(wins / trades, 4) if trades else 0.0}


def overview(engine_status: dict[str, Any], market_gate: dict[str, Any],
             now: datetime | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().overview(engine_status, market_gate, now)

def board(engine_rows: list[dict[str, Any]]) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().board(engine_rows)

def positions(engine_status: dict[str, Any]) -> dict[str, Any]:
    """Compatibility facade; paper-position aggregation is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().positions(engine_status)

def trades(source: str, strategy_id: str | None, version: int | None, day: str | None,
           limit: int) -> dict[str, Any]:
    """Compatibility facade; query aggregation is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().trades(source, strategy_id, version, day, limit)

def compare() -> dict[str, Any]:
    """Compatibility facade; paper/backtest comparison is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().compare()

def versions(strategy_id: str | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().versions(strategy_id)
# ---------------- 复盘 / 迭代 / 复盘K线 ----------------
def review(strategy_id: str | None = None, version: int | None = None, day: str | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().review(strategy_id, version, day)

def iterations(strategy_id: str | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().iterations(strategy_id)

def iteration(iteration_id: str) -> Any:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().iteration(iteration_id)

def _day_trades(source: str, strategy_id: str | None, version: int | None,
                code: str, day: str) -> list[dict]:
    """Compatibility facade; day-trade projection is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().day_trades(source, strategy_id, version, code, day)


def kline(code: str, day: str, strategy_id: str | None = None, version: int | None = None,
          source: str = "paper") -> dict[str, Any]:
    """复盘K线：当日5分钟Bar + 指标 + 回合买卖点 + 复盘标点（应买未买/应卖未卖）。只读本地沉淀。"""
    from .indicators import macd, rsi
    from .strategy_set_data import _in_window, make_code_data
    from app.dependencies import get_strategy_set_read_service, get_strategy_set_replay_query_service

    read_service = get_strategy_set_read_service()
    replay_queries = get_strategy_set_replay_query_service()

    read_service.ensure_schema()
    target = pd.Timestamp(day).normalize()
    code = str(code).zfill(6)
    day_text = str(target.date())
    bars = replay_queries.minute_bars("bond", code, str(rules.BAR_MINUTES))
    if bars is None or len(bars) == 0:
        raise ValueError(f"本地没有 {code} 的5分钟数据")
    stamps = pd.to_datetime(bars["datetime"])
    days = sorted(set(stamps[stamps < target + pd.Timedelta(days=1)].dt.strftime("%Y-%m-%d")))[-20:]
    if not days or days[-1] != day_text:
        raise ValueError(f"{day_text} 没有 {code} 的5分钟数据")
    profile = replay_queries.bond_profile(code) or {}
    name = profile.get("name") or ""
    status = profile.get("status")
    stock_code = profile.get("stock_code")
    listing_date = profile.get("listing_date")
    stock_5m = _in_window(replay_queries.minute_bars("stock", stock_code, str(rules.BAR_MINUTES)), days) \
        if stock_code else None
    index_5m = _in_window(replay_queries.minute_bars("index", rules.INDEX_CODE, str(rules.BAR_MINUTES)), days)
    data = make_code_data(code, _in_window(bars, days), stock_5m, index_5m, name=name,
                          listing_date=listing_date, status=status, stock_code=stock_code)
    if data is None:
        raise ValueError("5分钟Bar不足，无法构建决策帧")
    full = data.frame
    mask = (full["day"] == target).to_numpy()
    if not mask.any():
        raise ValueError(f"{day_text} 没有 {code} 的5分钟数据")
    close = full["close"]
    # 5分钟均线与MACD直接按收盘价计算（决策帧只带15分钟均线与5分钟柱值）；KDJ 取决策帧里已算好的5分钟值
    ma5, ma10, ma20 = (close.rolling(n, min_periods=n).mean() for n in (5, 10, 20))
    macd_all = macd(close)

    def column(values: Any) -> list:
        return [None if pd.isna(v) else round(float(v), 4) for v in values.to_numpy()[mask]]

    times = [pd.Timestamp(v).strftime("%Y-%m-%d %H:%M:%S") for v in full["dt"].to_numpy()[mask]]
    trades = _day_trades(source, strategy_id, version, code, day_text)
    marks: list[dict[str, Any]] = []
    in_pool = None
    if strategy_id:
        context = read_service.kline_review_context(
            strategy_id, version, code, day_text, source,
        )
        marks = context["marks"]
        in_pool = context["in_pool"]
    return {"ok": True, "paper_only": True, "code": code, "name": name or data.name,
            "day": day_text, "times": times,
            "ohlc": [[round(float(o), 4), round(float(c), 4), round(float(lo), 4), round(float(h), 4)]
                     for o, c, lo, h in zip(full["open"].to_numpy()[mask], full["close"].to_numpy()[mask],
                                            full["low"].to_numpy()[mask], full["high"].to_numpy()[mask], strict=True)],
            "volume": [round(float(v), 2) for v in full["volume"].to_numpy()[mask]],
            "indicators": {"ma5": column(ma5), "ma10": column(ma10), "ma20": column(ma20),
                           "dif": column(macd_all["dif"]), "dea": column(macd_all["dea"]),
                           "hist": column(macd_all["hist"]),
                           "kdj_k": column(full["k"]), "kdj_d": column(full["d"]), "kdj_j": column(full["j"]),
                           "rsi": column(rsi(full["close"], 14))},
            "trades": trades, "marks": marks, "in_pool": in_pool,
            "kdj15": {"k": column(full["k15l"]), "d": column(full["d15l"]), "j": column(full["j15l"])}}
