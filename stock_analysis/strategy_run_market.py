# -*- coding: utf-8 -*-
"""Read-only, run-scoped market data adapter for PAPER_ONLY strategy instances.

Reads only the ten codes frozen in strategy_run_universe. It never fetches an
unbounded market universe and never places orders.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

from . import store, strategy_run_lifecycle

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=EXCHANGE_TZ)
        return dt.astimezone(EXCHANGE_TZ)
    except (TypeError, ValueError):
        return None


def get_run_market(run_id: str, *, now: datetime | None = None,
                   quote_max_age_seconds: int = 90,
                   bar_max_age_seconds: int = 420,
                   bars_limit: int = 120) -> dict[str, Any]:
    """Return quote freshness and bounded 5m history for the fixed run universe."""
    universe = strategy_run_lifecycle.get_universe(run_id)
    if len(universe) != 10:
        raise ValueError("运行实例尚未固定恰好10只标的，禁止读取执行行情")
    current = (now or datetime.now(EXCHANGE_TZ)).astimezone(EXCHANGE_TZ)
    codes = [str(item["code"]) for item in universe]
    placeholders = ",".join("?" for _ in codes)
    store.ensure_schema if hasattr(store, "ensure_schema") else None
    conn = store.connect()
    tick_rows = conn.execute(
        f"""SELECT t.code,t.ts,t.price,t.volume,t.amount
            FROM market_tick t
            JOIN (SELECT code,MAX(ts) AS ts FROM market_tick
                  WHERE code IN ({placeholders}) GROUP BY code) latest
              ON latest.code=t.code AND latest.ts=t.ts""", codes
    ).fetchall()
    ticks = {str(r[0]): r for r in tick_rows}
    results = []
    for code in codes:
        tick = ticks.get(code)
        tick_dt = _parse_dt(tick[1]) if tick else None
        tick_age = (current - tick_dt).total_seconds() if tick_dt else None
        bars = conn.execute(
            """SELECT dt,open,high,low,close,volume
               FROM minute_bar
               WHERE asset='bond' AND code=? AND period='5m'
               ORDER BY dt DESC LIMIT ?""", (code, max(1, min(int(bars_limit), 500)))
        ).fetchall()
        bars = list(reversed(bars))
        latest_bar_dt = _parse_dt(bars[-1][0]) if bars else None
        bar_age = (current - latest_bar_dt).total_seconds() if latest_bar_dt else None
        quote_fresh = tick_age is not None and 0 <= tick_age <= quote_max_age_seconds
        bar_fresh = bar_age is not None and 0 <= bar_age <= bar_max_age_seconds
        results.append({
            "code": code,
            "quote": ({"timestamp": str(tick[1]), "price": float(tick[2]),
                       "volume": tick[3], "amount": tick[4],
                       "age_seconds": round(tick_age, 1)} if tick and tick[2] is not None else None),
            "quote_fresh": bool(quote_fresh),
            "bars_5m": [{"dt": str(r[0]), "open": r[1], "high": r[2],
                         "low": r[3], "close": r[4], "volume": r[5]} for r in bars],
            "latest_bar_at": str(bars[-1][0]) if bars else None,
            "bar_age_seconds": round(bar_age, 1) if bar_age is not None else None,
            "bar_fresh": bool(bar_fresh),
            "eligible_for_new_signal": bool(quote_fresh and bar_fresh),
            "reasons": [reason for condition, reason in (
                (not quote_fresh, "实时行情缺失或超过新鲜度阈值"),
                (not bar_fresh, "5分钟K线缺失或超过新鲜度阈值"),
            ) if condition],
        })
    ready = all(item["eligible_for_new_signal"] for item in results)
    return {
        "run_id": str(run_id), "as_of": current.isoformat(),
        "universe_count": len(results), "fresh_count": sum(x["eligible_for_new_signal"] for x in results),
        "market_ready": ready, "execution_connected": False, "paper_only": True,
        "items": results,
        "note": "只读行情诊断；尚未启动信号循环或模拟撮合。",
    }
