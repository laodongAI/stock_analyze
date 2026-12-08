# -*- coding: utf-8 -*-
"""Strict 30-minute aggregation from stored 5-minute bond bars.

The source timestamps are bar-end timestamps (see data.bar_grid). A 30m bar is
published only when its six expected 5m bars exist on the same trading session.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from . import data, store, strategy_run_lifecycle

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=EXCHANGE_TZ)
        return parsed.astimezone(EXCHANGE_TZ)
    except (TypeError, ValueError):
        return None


def _key(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=EXCHANGE_TZ)
    return value.astimezone(EXCHANGE_TZ).replace(microsecond=0).isoformat()


def _exchange_now(value: datetime | None) -> datetime:
    current = value or datetime.now(EXCHANGE_TZ)
    if current.tzinfo is None:
        return current.replace(tzinfo=EXCHANGE_TZ)
    return current.astimezone(EXCHANGE_TZ)


def _finite(row: Any) -> bool:
    try:
        return all(isfinite(float(row[k])) for k in ("open", "high", "low", "close", "volume"))
    except (TypeError, ValueError, KeyError):
        return False


def aggregate_30m(bars_5m: list[dict[str, Any]], *, now: datetime | None = None) -> dict[str, Any]:
    """Aggregate only complete, aligned 30m bars; report missing 5m constituents."""
    current = _exchange_now(now)
    by_day: dict[str, dict[str, dict[str, Any]]] = {}
    for row in bars_5m:
        dt = _parse_dt(row.get("dt"))
        if dt is None or not _finite(row):
            continue
        day = dt.date().isoformat()
        by_day.setdefault(day, {})[_key(dt)] = row

    complete: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    for day in sorted(by_day):
        day_ts = datetime.fromisoformat(day)
        if not store.is_trading_day(day_ts.date()):
            continue
        expected_5m = [x.to_pydatetime().replace(tzinfo=EXCHANGE_TZ)
                       for x in data.bar_grid(day_ts, 5)]
        expected_30m = [x.to_pydatetime().replace(tzinfo=EXCHANGE_TZ)
                        for x in data.bar_grid(day_ts, 30)]
        source = by_day[day]
        for index, end_at in enumerate(expected_30m):
            constituents = expected_5m[index * 6:(index + 1) * 6]
            if len(constituents) != 6 or constituents[-1] != end_at:
                continue
            if end_at > current:
                continue
            keys = [_key(ts) for ts in constituents]
            missing = [key for key in keys if key not in source]
            if missing:
                incomplete.append({"bar_end": _key(end_at), "missing_5m": missing})
                continue
            rows = [source[key] for key in keys]
            if not all(_finite(row) for row in rows):
                incomplete.append({"bar_end": _key(end_at), "missing_5m": [],
                                   "reason": "5分钟Bar包含非有限数值"})
                continue
            opens = [float(row["open"]) for row in rows]
            highs = [float(row["high"]) for row in rows]
            lows = [float(row["low"]) for row in rows]
            closes = [float(row["close"]) for row in rows]
            if any(lo > hi for lo, hi in zip(lows, highs)):
                incomplete.append({"bar_end": _key(end_at), "missing_5m": [],
                                   "reason": "5分钟Bar高低价关系异常"})
                continue
            complete.append({
                "bar_start": _key(constituents[0] - timedelta(minutes=5)),
                "bar_end": _key(end_at),
                "open": opens[0], "high": max(highs), "low": min(lows),
                "close": closes[-1],
                "volume": sum(float(row["volume"]) for row in rows),
                "source_count": 6, "complete": True,
            })
    return {"bars_30m": complete, "complete_count": len(complete),
            "incomplete_count": len(incomplete), "incomplete": incomplete,
            "time_semantics": "bar_end", "paper_only": True}


def get_run_30m(run_id: str, *, now: datetime | None = None,
                source_limit: int = 500, result_limit: int = 80) -> dict[str, Any]:
    """Read and aggregate bounded 5m history for the run's frozen ten-code universe."""
    universe = strategy_run_lifecycle.get_universe(run_id)
    if len(universe) != 10:
        raise ValueError("运行实例尚未固定恰好10只标的，禁止读取30分钟K线")
    current = _exchange_now(now)
    codes = [str(item["code"]) for item in universe]
    items = []
    conn = store.connect()
    try:
        for code in codes:
            rows = conn.execute(
                """SELECT dt,open,high,low,close,volume FROM minute_bar
                   WHERE asset='bond' AND code=? AND period='5m'
                   ORDER BY dt DESC LIMIT ?""",
                (code, max(6, min(int(source_limit), 1000))),
            ).fetchall()
            source = [{"dt": str(r[0]), "open": r[1], "high": r[2], "low": r[3],
                       "close": r[4], "volume": r[5]} for r in reversed(rows)]
            aggregated = aggregate_30m(source, now=current)
            bars = aggregated["bars_30m"][-max(1, min(int(result_limit), 200)):]
            items.append({
                "code": code, "bars_30m": bars,
                "complete_count": len(bars),
                "incomplete_count": aggregated["incomplete_count"],
                "latest_bar_at": bars[-1]["bar_end"] if bars else None,
                "incomplete": aggregated["incomplete"][-20:],
            })
    finally:
        conn.close()
    return {
        "run_id": str(run_id), "as_of": current.isoformat(),
        "universe_count": len(items),
        "complete_bar_count": sum(x["complete_count"] for x in items),
        "incomplete_bar_count": sum(x["incomplete_count"] for x in items),
        "timeframe": "30m", "source_timeframe": "5m",
        "time_semantics": "bar_end", "paper_only": True,
        "execution_connected": False, "items": items,
        "note": "仅输出交易时段网格对齐且六根5分钟Bar齐全的30分钟Bar；不完整Bar不会进入趋势或信号判断。",
    }
