# -*- coding: utf-8 -*-
"""策略集监控视图聚合：总览、决策看板、对比表、成交流水。纯读操作，供 API 层调用。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from . import store, strategy_set_presets as presets, strategy_set_rules as rules, strategy_set_store as rs_store

# 15分钟节点（连续竞价时段内的Bar结束时刻）
_NODES = [9 * 60 + 30 + 15 * k for k in range(1, 9)] + [13 * 60 + 15 * k for k in range(1, 9)]


def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def node_clock(now: datetime | None = None) -> dict[str, Any]:
    """当前时刻相对15分钟节点的位置：处于哪个相位、距下一个节点还有多久。"""
    current = store._exchange_local_datetime(now)
    minute = current.hour * 60 + current.minute
    trading = store.is_trading_time(current)
    out: dict[str, Any] = {"now": current.strftime("%Y-%m-%d %H:%M:%S"), "market_open": trading}
    if trading:
        distance, node = min((abs(minute - n), n) for n in _NODES)
        phase = "AT" if minute == node else "POST" if minute > node else "PRE"
        out.update({"phase": phase if distance <= 5 else "off",
                    "node": _hhmm(node), "minutes_to_node": node - minute, "in_window": distance <= 5})
    else:
        out.update({"phase": "closed", "node": None, "in_window": False})
    # 下一个节点：当日剩余节点优先（午休时是 13:15），否则是下一个交易日的首个节点
    upcoming: list[datetime] = []
    if store.is_trading_day(current.date()):
        upcoming = [current.replace(hour=n // 60, minute=n % 60, second=0, microsecond=0)
                    for n in _NODES]
        upcoming = [x for x in upcoming if x > current]
    if not upcoming:
        day = current.date() + timedelta(days=1)
        while not store.is_trading_day(day):
            day += timedelta(days=1)
        first = _NODES[0]
        upcoming = [current.replace(year=day.year, month=day.month, day=day.day,
                                    hour=first // 60, minute=first % 60, second=0, microsecond=0)]
    target = upcoming[0]
    out.update({"next_node": target.strftime("%H:%M"), "next_node_at": target.isoformat(),
                "seconds_to_next_node": max(0, int((target - current).total_seconds()))})
    return out


def _sum_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    trades = sum(int(x.get("trades") or 0) for x in items)
    wins = sum(int(x.get("wins") or 0) for x in items)
    return {"trades": trades, "wins": wins, "pnl": round(sum(float(x.get("pnl") or 0) for x in items), 2),
            "fees": round(sum(float(x.get("fees") or 0) for x in items), 2),
            "win_rate": round(wins / trades, 4) if trades else 0.0}


def overview(engine_status: dict[str, Any], market_gate: dict[str, Any],
             now: datetime | None = None) -> dict[str, Any]:
    """监控总览：节点时钟、创业板门禁、每套策略集的版本与模拟/回测摘要。"""
    rs_store.ensure_schema()
    current = store._exchange_local_datetime(now)
    today = current.date().isoformat()
    versions = rs_store.list_versions()
    configs = rs_store.list_run_configs()
    by_id: dict[str, list[dict[str, Any]]] = {}
    for record in versions:
        by_id.setdefault(record["strategy_id"], []).append(record)
    live = {(s["strategy_id"], s["version"]): s for s in engine_status.get("sessions", [])}
    known = [p.strategy_id for p in presets.PRESETS]
    order = known + sorted(set(by_id) - set(known))
    sets = []
    for strategy_id in order:
        rows = sorted(by_id.get(strategy_id, []), key=lambda r: r["version"])
        runs = [c for c in configs if c["strategy_id"] == strategy_id]
        active = next((c["version"] for c in runs if c["is_active"]), rows[-1]["version"] if rows else None)
        paper_versions = [c["version"] for c in runs if c["paper_enabled"]]
        latest = rows[-1] if rows else None
        name = latest["name"] if latest else strategy_id
        paper_today = _sum_metrics([rs_store.trade_metrics("paper", strategy_id, v, day=today)
                                    for v in paper_versions])
        paper_total = _sum_metrics([rs_store.trade_metrics("paper", strategy_id, v)
                                    for v in paper_versions])
        backtest = rs_store.latest_backtest(strategy_id, active) if active else None
        sets.append({
            "strategy_id": strategy_id, "name": name,
            "description": latest["description"] if latest else "",
            "regularities": latest["definition"].get("regularities", "") if latest else "",
            "latest_version": latest["version"] if latest else None,
            "active_version": active, "paper_versions": paper_versions,
            "versions": [{"version": r["version"], "origin": r["origin"], "created_at": r["created_at"],
                          "parent_version": r["parent_version"], "reason": r["reason"],
                          "is_active": any(c["version"] == r["version"] and c["is_active"] for c in runs),
                          "paper_enabled": r["version"] in paper_versions} for r in rows],
            "paper": {"today": paper_today, "total": paper_total,
                      "days": max((len(rs_store.trading_days_with_trades("paper", strategy_id, v))
                                   for v in paper_versions), default=0)},
            "backtest": None if not backtest else {
                "metrics": backtest.get("metrics"), "window": backtest.get("window"),
                "fills": backtest.get("fills"), "fees": backtest.get("fees"),
                "events": backtest.get("events")},
            "live": live.get((strategy_id, active)),
        })
    return {"ok": True, "paper_only": True, "as_of": current.isoformat(),
            "node_clock": node_clock(current), "market_gate": market_gate,
            "engine": engine_status, "sets": sets}


def board(engine_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """决策看板：每套启用了模拟的策略集 × 监控池内每只券的最新判定与条件清单。"""
    return {"ok": True, "paper_only": True, "boards": engine_rows,
            "updated_at": store._exchange_local_datetime().isoformat()}


def positions(engine_status: dict[str, Any]) -> dict[str, Any]:
    """实时模拟的当前持仓（含在途委托）；另有引擎内存态时以引擎为准（带最新浮盈）。"""
    rs_store.ensure_schema()
    out = []
    live = {(s["strategy_id"], s["version"]): s for s in engine_status.get("sessions", [])}
    for config in rs_store.paper_enabled_versions():
        sid, version = config["strategy_id"], config["version"]
        session = live.get((sid, version))
        rows = rs_store.list_positions(sid, version, status="open")
        pending = {(o["code"]): o for o in rs_store.list_orders(sid, version, status="pending")}
        for row in rows:
            out.append({**row, "strategy_id": sid, "version": version,
                        "avg_price": round(row["amount"] / row["quantity"], 4) if row["quantity"] else None,
                        "pending": pending.get(row["code"])})
    return {"ok": True, "paper_only": True, "positions": out,
            "sessions": engine_status.get("sessions", [])}


def trades(source: str, strategy_id: str | None, version: int | None, day: str | None,
           limit: int) -> dict[str, Any]:
    rows = rs_store.list_trades(source=source, strategy_id=strategy_id, version=version, day=day, limit=limit)
    metrics = rs_store.trade_metrics(source, strategy_id or "", version or 0) if strategy_id and version else None
    return {"ok": True, "source": source, "trades": rows, "summary": metrics}


def compare() -> dict[str, Any]:
    """各策略集各版本：回测 vs 模拟实测 并排对比。"""
    rs_store.ensure_schema()
    backtests: dict[tuple[str, int], dict[str, Any]] = {}
    for row in store.connect().execute("SELECT run_id FROM rs_backtest ORDER BY created_at DESC LIMIT 30"
                                       ).fetchall():
        record = rs_store.get_backtest(row[0])
        if not record:
            continue
        for item in (record.get("results") or {}).get("sets", []):
            key = (item.get("strategy_id"), int(item.get("version") or 0))
            backtests.setdefault(key, {"run_id": row[0], "created_at": record["created_at"],
                                       "metrics": item.get("metrics"), "window": record.get("window_start"),
                                       "trades": (item.get("metrics") or {}).get("trades"),
                                       "fees": item.get("fees"), "fills": item.get("fills")})
    configs = {(c["strategy_id"], c["version"]): c for c in rs_store.list_run_configs()}
    rows = []
    for record in rs_store.list_versions():
        key = (record["strategy_id"], record["version"])
        config = configs.get(key, {})
        paper = rs_store.trade_metrics("paper", *key)
        days = rs_store.trading_days_with_trades("paper", *key)
        backtest = backtests.get(key)
        rows.append({"strategy_id": key[0], "version": key[1], "name": record["name"],
                     "origin": record["origin"], "created_at": record["created_at"],
                     "is_active": bool(config.get("is_active")), "paper_enabled": bool(config.get("paper_enabled")),
                     "change_summary": record.get("change_summary"),
                     "backtest": backtest,
                     "paper": {**paper, "days": len(days), "first_day": days[0] if days else None,
                               "last_day": days[-1] if days else None}})
    rows.sort(key=lambda r: (r["strategy_id"], r["version"]))
    return {"ok": True, "rows": rows}


def versions(strategy_id: str | None = None) -> dict[str, Any]:
    rs_store.ensure_schema()
    return {"ok": True, "versions": rs_store.list_versions(strategy_id),
            "run_configs": rs_store.list_run_configs()}


# ---------------- 复盘 / 迭代 / 复盘K线 ----------------
def review(strategy_id: str | None = None, version: int | None = None, day: str | None = None) -> dict[str, Any]:
    """复盘报告：指定策略集+版本(+日期)；不指定日期取最近一次。available 列出全部可选报告。"""
    rs_store.ensure_schema()
    record = None
    if strategy_id:
        if version and day:
            record = rs_store.get_review(day, strategy_id, version)
        else:
            record = rs_store.latest_review(strategy_id, version)
    return {"ok": True, "paper_only": True, "review": record, "available": rs_store.list_reviews()}


def iterations(strategy_id: str | None = None) -> dict[str, Any]:
    """迭代记录时间线 + 迭代任务状态。"""
    from . import strategy_set_evolution

    rs_store.ensure_schema()
    return {"ok": True, "iterations": rs_store.list_iterations(strategy_id, limit=200),
            "status": strategy_set_evolution.status()}


def iteration(iteration_id: str) -> dict[str, Any]:
    rs_store.ensure_schema()
    return rs_store.get_iteration(str(iteration_id))


def _day_trades(source: str, strategy_id: str | None, version: int | None, code: str, day: str) -> list[dict]:
    """某券某日的回合（K线买卖点）：模拟实测读账本，历史回放读最近一次回测结果。"""
    if source == "paper":
        rows = rs_store.list_trades("paper", strategy_id, version, day=day, code=code, limit=500)
    else:
        item = rs_store.latest_backtest(strategy_id, version) if strategy_id and version else None
        rows = [t for t in (item or {}).get("trades") or [] if str(t.get("code")) == code and t.get("day") == day]
    return [{"trade_id": t.get("trade_id"), "strategy_id": t.get("strategy_id"), "version": t.get("version"),
             "entry_time": t.get("entry_at"), "exit_time": t.get("exit_at"),
             "entry_price": t.get("entry_price"), "exit_price": t.get("exit_price"), "ret": t.get("ret"),
             "pnl": t.get("pnl"), "exit_reason": t.get("exit_reason"), "stages": t.get("stages") or []}
            for t in rows]


def kline(code: str, day: str, strategy_id: str | None = None, version: int | None = None,
          source: str = "paper") -> dict[str, Any]:
    """复盘K线：当日5分钟Bar + 指标 + 回合买卖点 + 复盘标点（应买未买/应卖未卖）。只读本地沉淀。"""
    from .indicators import macd, rsi
    from .strategy_set_data import _in_window, make_code_data

    rs_store.ensure_schema()
    target = pd.Timestamp(day).normalize()
    code = str(code).zfill(6)
    day_text = str(target.date())
    bars = store.load_minute("bond", code, str(rules.BAR_MINUTES))
    if bars is None or len(bars) == 0:
        raise ValueError(f"本地没有 {code} 的5分钟数据")
    stamps = pd.to_datetime(bars["datetime"])
    days = sorted(set(stamps[stamps < target + pd.Timedelta(days=1)].dt.strftime("%Y-%m-%d")))[-20:]
    if not days or days[-1] != day_text:
        raise ValueError(f"{day_text} 没有 {code} 的5分钟数据")
    profile = store.connect().execute(
        "SELECT name,status,stock_code,listing_date FROM bond_profile WHERE code=?", (code,)).fetchone()
    name, status, stock_code, listing_date = profile if profile else ("", None, None, None)
    stock_5m = _in_window(store.load_minute("stock", stock_code, str(rules.BAR_MINUTES)), days) \
        if stock_code else None
    index_5m = _in_window(store.load_minute("index", rules.INDEX_CODE, str(rules.BAR_MINUTES)), days)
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
        record = rs_store.latest_review(strategy_id, version) if version else rs_store.latest_review(strategy_id)
        marks = [m for m in (record or {}).get("marks") or []
                 if str(m.get("code")) == code and m.get("day") == day_text]
        if source == "paper" and version:
            # 以当日最后一次选池为准：该券是否在监控池内
            for event in rs_store.list_events("paper", strategy_id, version, day=day_text, event_type="pool", limit=5):
                in_pool = code in {str(c) for c in (event.get("detail") or {}).get("codes") or []}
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
