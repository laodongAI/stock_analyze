# -*- coding: utf-8 -*-
"""已批准策略版本的操盘手法配置与独立模拟账户。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from . import fusion_live, store


def ensure_schema() -> None:
    fusion_live.ensure_schema()
    conn = store.connect()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS fusion_paper_method_config (
      strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
      method_name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
      initial_cash REAL NOT NULL DEFAULT 100000,
      max_position_quantity INTEGER NOT NULL DEFAULT 100,
      max_single_position_ratio REAL NOT NULL DEFAULT 0.2,
      max_total_exposure REAL NOT NULL DEFAULT 0.5,
      max_daily_loss_ratio REAL NOT NULL DEFAULT 0.03,
      max_trade_risk_ratio REAL NOT NULL DEFAULT 0.02,
      updated_at TEXT NOT NULL,
      PRIMARY KEY(strategy_id,strategy_version)
    );
    CREATE TABLE IF NOT EXISTS fusion_paper_account (
      account_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL,
      strategy_version INTEGER NOT NULL, initial_cash REAL NOT NULL,
      status TEXT NOT NULL DEFAULT 'active',
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      UNIQUE(strategy_id,strategy_version)
    );
    """)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(fusion_paper_method_config)")}
    if "max_trade_risk_ratio" not in columns:
        conn.execute("ALTER TABLE fusion_paper_method_config ADD COLUMN max_trade_risk_ratio REAL NOT NULL DEFAULT 0.02")
    conn.commit()


def _account_id(strategy_id: str, version: int) -> str:
    return f"{strategy_id}@{int(version)}"


def list_methods() -> dict[str, Any]:
    ensure_schema()
    conn = store.connect()
    approved = conn.execute(
        """SELECT DISTINCT strategy_id,strategy_version
           FROM fusion_live_approval WHERE approved=1
           ORDER BY strategy_id,strategy_version"""
    ).fetchall()
    now = datetime.now(timezone.utc).isoformat()
    methods = []
    for strategy_id, version in approved:
        definition = store.get_fusion_strategy(str(strategy_id), int(version)) or {}
        execution = definition.get("execution") or {}
        configured_quantity = int(execution.get("paper_quantity") or 0)
        stop_loss_pct = execution.get("stop_loss_pct")
        if stop_loss_pct is None:
            stop_loss_pct = (definition.get("risk") or {}).get("stop_loss_pct")
        try:
            stop_loss_value = float(stop_loss_pct)
            if 1 < stop_loss_value <= 50:
                stop_loss_value /= 100.0
            risk_ready = 0 < stop_loss_value <= 0.5
        except (TypeError, ValueError):
            stop_loss_value, risk_ready = None, False
        existing = conn.execute(
            """SELECT method_name,enabled,initial_cash,max_position_quantity,
                      max_single_position_ratio,max_total_exposure,max_daily_loss_ratio,max_trade_risk_ratio
               FROM fusion_paper_method_config WHERE strategy_id=? AND strategy_version=?""",
            (strategy_id, int(version)),
        ).fetchone()
        if not existing:
            method_name = str(definition.get("name") or strategy_id)
            initial_cash = 100_000.0
            max_quantity = max(50, configured_quantity // 10 * 10) if configured_quantity else 100
            conn.execute(
                """INSERT INTO fusion_paper_method_config
                   (strategy_id,strategy_version,method_name,enabled,initial_cash,
                    max_position_quantity,max_single_position_ratio,max_total_exposure,
                    max_daily_loss_ratio,updated_at)
                   VALUES (?,?,?,0,?,?,0.2,0.5,0.03,?)""",
                (strategy_id, int(version), method_name, initial_cash, max_quantity, now),
            )
            existing = (method_name, 0, initial_cash, max_quantity, 0.2, 0.5, 0.03, 0.02)
        account_id = _account_id(str(strategy_id), int(version))
        conn.execute(
            """INSERT OR IGNORE INTO fusion_paper_account
               (account_id,strategy_id,strategy_version,initial_cash,status,created_at,updated_at)
               VALUES (?,?,?,?,'active',?,?)""",
            (account_id, strategy_id, int(version), float(existing[2]), now, now),
        )
        methods.append({
            "account_id": account_id, "strategy_id": str(strategy_id),
            "strategy_version": int(version), "method_name": str(existing[0]),
            "enabled": bool(existing[1]), "initial_cash": float(existing[2]),
            "max_position_quantity": int(existing[3]),
            "max_single_position_ratio": float(existing[4]),
            "max_total_exposure": float(existing[5]),
            "max_daily_loss_ratio": float(existing[6]),
            "max_trade_risk_ratio": float(existing[7]),
            "strategy_max_quantity": configured_quantity,
            "stop_loss_pct": stop_loss_value,
            "risk_ready": risk_ready,
            "config_ready": configured_quantity >= 50 and risk_ready,
        })
    conn.commit()
    return {"methods": methods, "enabled_count": sum(1 for item in methods if item["enabled"])}


def save_methods(items: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(items, list):
        raise ValueError("methods必须是数组")
    ensure_schema()
    conn = store.connect()
    approved = {
        (str(row[0]), int(row[1]))
        for row in conn.execute(
            "SELECT DISTINCT strategy_id,strategy_version FROM fusion_live_approval WHERE approved=1"
        ).fetchall()
    }
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for item in items:
            strategy_id = str(item.get("strategy_id") or "").strip()
            version = int(item.get("strategy_version") or 0)
            if (strategy_id, version) not in approved:
                raise ValueError(f"策略{strategy_id}@{version}尚未批准，不能配置为操盘手法")
            definition = store.get_fusion_strategy(strategy_id, version) or {}
            strategy_execution = definition.get("execution") or {}
            strategy_max = int(strategy_execution.get("paper_quantity") or 0)
            stop_loss_pct = strategy_execution.get("stop_loss_pct")
            if stop_loss_pct is None:
                stop_loss_pct = (definition.get("risk") or {}).get("stop_loss_pct")
            if stop_loss_pct is None:
                raise ValueError(f"{strategy_id}@{version}未配置止损比例，不能启用自动模拟")
            try:
                stop_loss_value = float(stop_loss_pct)
                if 1 < stop_loss_value <= 50:
                    stop_loss_value /= 100.0
            except (TypeError, ValueError):
                stop_loss_value = 0.0
            if not 0 < stop_loss_value <= 0.5:
                raise ValueError(f"{strategy_id}@{version}止损比例无效，必须大于0且不超过50%")
            max_quantity = int(item.get("max_position_quantity") or strategy_max)
            if strategy_max < 50 or max_quantity < 50 or max_quantity % 10 or max_quantity > strategy_max:
                raise ValueError(f"{strategy_id}@{version}最大持仓数量必须为50张以上、10张整数倍且不超过策略配置")
            initial_cash = float(item.get("initial_cash", 100_000))
            if not 1_000 <= initial_cash <= 100_000_000:
                raise ValueError("每个独立模拟账户初始资金需在1000至1亿元之间")
            single = float(item.get("max_single_position_ratio", 0.2))
            total = float(item.get("max_total_exposure", 0.5))
            daily_loss = float(item.get("max_daily_loss_ratio", 0.03))
            trade_risk = float(item.get("max_trade_risk_ratio", 0.02))
            if not 0 < single <= 1 or not 0 < total <= 1 or single > total:
                raise ValueError("单券仓位上限必须大于0且不超过总仓位上限")
            if not 0 < daily_loss <= 0.1:
                raise ValueError("单日亏损保护需在0至10%之间")
            if not 0 < trade_risk <= 0.02:
                raise ValueError("单笔风险上限需大于0且不得超过账户权益2%")
            existing_account = conn.execute(
                """SELECT initial_cash FROM fusion_paper_account
                   WHERE strategy_id=? AND strategy_version=?""",
                (strategy_id, version),
            ).fetchone()
            fill_count = conn.execute(
                """SELECT COUNT(*) FROM fusion_paper_fill f
                   JOIN fusion_paper_order o ON o.order_id=f.order_id
                   WHERE o.strategy_id=? AND o.strategy_version=?""",
                (strategy_id, version),
            ).fetchone()[0]
            if existing_account and int(fill_count) > 0 and abs(float(existing_account[0]) - initial_cash) > 0.01:
                raise ValueError(f"{strategy_id}@{version}已有成交记录，不能修改历史账户初始资金")
            method_name = str(item.get("method_name") or definition.get("name") or strategy_id).strip()
            if not method_name:
                raise ValueError("操盘手法名称不能为空")
            enabled = 1 if bool(item.get("enabled")) else 0
            conn.execute(
                """INSERT INTO fusion_paper_method_config
                   (strategy_id,strategy_version,method_name,enabled,initial_cash,
                    max_position_quantity,max_single_position_ratio,max_total_exposure,
                    max_daily_loss_ratio,max_trade_risk_ratio,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(strategy_id,strategy_version) DO UPDATE SET
                     method_name=excluded.method_name,enabled=excluded.enabled,
                     initial_cash=excluded.initial_cash,
                     max_position_quantity=excluded.max_position_quantity,
                     max_single_position_ratio=excluded.max_single_position_ratio,
                     max_total_exposure=excluded.max_total_exposure,
                     max_daily_loss_ratio=excluded.max_daily_loss_ratio,
                     max_trade_risk_ratio=excluded.max_trade_risk_ratio,
                     updated_at=excluded.updated_at""",
                (strategy_id, version, method_name, enabled, initial_cash, max_quantity,
                 single, total, daily_loss, trade_risk, now),
            )
            account_id = _account_id(strategy_id, version)
            conn.execute(
                """INSERT INTO fusion_paper_account
                   (account_id,strategy_id,strategy_version,initial_cash,status,created_at,updated_at)
                   VALUES (?,?,?,?,'active',?,?)
                   ON CONFLICT(strategy_id,strategy_version) DO UPDATE SET
                     initial_cash=excluded.initial_cash,updated_at=excluded.updated_at""",
                (account_id, strategy_id, version, initial_cash, now, now),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return list_methods()


def evaluate_entry_capacity(
    strategy_id: str, version: int, code: str, price: float,
    current_quantity: int, requested_target_quantity: int,
    account: dict[str, Any] | None, *,
    stop_loss_pct: float | None,
    max_single_position_ratio: float,
    max_total_exposure: float,
    max_daily_loss_ratio: float,
    max_trade_risk_ratio: float,
) -> dict[str, Any]:
    """按账户权益、总暴露、单券暴露、日亏损和单笔2%风险预算限制目标仓位。"""
    if not account or account.get("equity") is None or account.get("market_value") is None:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "独立账户权益或持仓市值不完整，禁止新增风险"}
    if int(account.get("stale_quote_count") or 0) > 0:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "已有持仓行情过期，先恢复持仓行情再评估新增风险"}
    equity = float(account["equity"])
    if equity <= 0 or float(price) <= 0:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "账户权益或转债价格无效"}
    if stop_loss_pct is None:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "策略未配置止损比例，无法计算单笔2%风险预算"}
    stop = float(stop_loss_pct)
    if 1 < stop <= 50:
        stop /= 100.0
    if not 0 < stop <= 0.5:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "策略止损比例无效，无法计算单笔风险"}
    today = store._exchange_local_datetime().date().isoformat()
    daily_pnl = store.connect().execute(
        """SELECT COALESCE(SUM(pnl),0) FROM fusion_paper_event
           WHERE strategy_id=? AND strategy_version=? AND event_type='exit'
             AND substr(occurred_at,1,10)=?""",
        (strategy_id, int(version), today),
    ).fetchone()[0]
    daily_loss_ratio = min(0.0, float(daily_pnl or 0)) / float(account["initial_cash"])
    if daily_loss_ratio <= -float(max_daily_loss_ratio):
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": f"当日已实现亏损达到账户资金{abs(daily_loss_ratio)*100:.2f}%，触发日亏损保护"}
    position = next((item for item in account.get("positions", [])
                     if str(item.get("code")) == str(code)), None)
    current_position_value = (float(position["last_price"]) * int(position["quantity"])
                              if position and position.get("last_price") is not None
                              else float(current_quantity) * float(price))
    total_market_value = float(account["market_value"]) + float(account.get("reserved_exposure") or 0)
    total_capacity = max(0.0, equity * float(max_total_exposure) - total_market_value)
    max_total_target = int(
        (int(current_quantity) + total_capacity / float(price)) // 10
    ) * 10
    available_cash = float(account.get("available_cash") or 0)
    cash_capacity_quantity = int(available_cash / float(price) // 10) * 10
    max_cash_target = int(current_quantity) + cash_capacity_quantity
    max_single_target = int(
        (equity * float(max_single_position_ratio) / float(price)) // 10
    ) * 10
    max_risk_target = int(
        (equity * float(max_trade_risk_ratio) / (float(price) * stop)) // 10
    ) * 10
    allowed_target = min(int(requested_target_quantity), max_total_target,
                         max_single_target, max_risk_target, max_cash_target)
    if allowed_target <= int(current_quantity):
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "单券仓位、总仓位或单笔2%风险预算已达到上限",
                "daily_loss_ratio": daily_loss_ratio,
                "max_total_target": max_total_target,
                "max_single_target": max_single_target,
                "max_risk_target": max_risk_target,
        "max_cash_target": max_cash_target,
                "max_cash_target": max_cash_target}
    return {
        "allowed": True, "target_quantity": allowed_target,
        "reason": "账户风险预算校验通过",
        "daily_loss_ratio": daily_loss_ratio,
        "max_total_target": max_total_target,
        "max_single_target": max_single_target,
        "max_risk_target": max_risk_target,
    }


def list_accounts() -> dict[str, Any]:
    methods = list_methods()["methods"]
    conn = store.connect()
    now_local = datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    accounts = []
    for method in methods:
        sid, version = method["strategy_id"], method["strategy_version"]
        initial = float(method["initial_cash"])
        rows = conn.execute(
            """SELECT o.side,f.price,f.quantity,f.fee,f.slippage
               FROM fusion_paper_fill f JOIN fusion_paper_order o ON o.order_id=f.order_id
               WHERE o.strategy_id=? AND o.strategy_version=?""", (sid, version)
        ).fetchall()
        buy_cost = sum(float(r[1]) * int(r[2]) * (1 + float(r[4])) + float(r[3])
                       for r in rows if r[0] == "BUY")
        sell_proceeds = sum(float(r[1]) * int(r[2]) * (1 - float(r[4])) - float(r[3])
                            for r in rows if r[0] == "SELL")
        cash_balance = initial - buy_cost + sell_proceeds
        pending_buys = conn.execute(
            """SELECT code,requested_quantity,filled_quantity
               FROM fusion_paper_order
               WHERE strategy_id=? AND strategy_version=? AND side='BUY' AND status='pending'""",
            (sid, version),
        ).fetchall()
        reserved_cash = 0.0
        reserved_exposure = 0.0
        pending_quote_unknown = 0
        for pending_code, requested_qty, filled_qty in pending_buys:
            remaining_qty = max(0, int(requested_qty) - int(filled_qty))
            if remaining_qty < 10:
                continue
            quote = store.load_minute_page("bond", str(pending_code), "1", limit=1)
            if quote is None or quote.empty:
                pending_quote_unknown += 1
                continue
            latest = quote.iloc[-1]
            stamp = pd.Timestamp(latest["datetime"])
            if stamp.tzinfo is not None:
                stamp = stamp.tz_convert(ZoneInfo("Asia/Shanghai")).tz_localize(None)
            last_price = float(latest["close"])
            quote_stale = (now_local - stamp.to_pydatetime()).total_seconds() > 1800
            if quote_stale or last_price <= 0:
                pending_quote_unknown += 1
                continue
            notional = last_price * remaining_qty
            reserved_exposure += notional
            # 未成交委托先预留本金和保守交易成本，防止同轮扫描跨券超配。
            reserved_cash += notional * 1.002 + 5.0
        available_cash = max(0.0, cash_balance - reserved_cash)
        positions = conn.execute(
            """SELECT code,entry_price,quantity,entry_fee,status
               FROM fusion_paper_position WHERE strategy_id=? AND strategy_version=?
                 AND status='open'""", (sid, version)
        ).fetchall()
        market_value = 0.0
        unrealized = 0.0
        stale_count = 0
        quote_count = 0
        position_items = []
        for code, entry_price, qty, entry_fee, _status in positions:
            quote = store.load_minute_page("bond", str(code), "1", limit=1)
            last_price = None
            stale = True
            quote_at = None
            if quote is not None and not quote.empty:
                latest = quote.iloc[-1]
                stamp = pd.Timestamp(latest["datetime"])
                if stamp.tzinfo is not None:
                    stamp = stamp.tz_convert(ZoneInfo("Asia/Shanghai")).tz_localize(None)
                last_price = float(latest["close"])
                quote_at = stamp.isoformat()
                stale = (now_local - stamp.to_pydatetime()).total_seconds() > 1800
            if last_price is not None and last_price > 0:
                market_value += last_price * int(qty)
                unrealized += (last_price - float(entry_price)) * int(qty) - float(entry_fee or 0)
                quote_count += 1
            if stale:
                stale_count += 1
            position_items.append({"code": str(code), "quantity": int(qty),
                "entry_price": float(entry_price), "last_price": last_price,
                "quote_at": quote_at, "quote_stale": stale})
        realized = conn.execute(
            """SELECT COALESCE(SUM(pnl),0) FROM fusion_paper_event
               WHERE strategy_id=? AND strategy_version=? AND event_type='exit'""",
            (sid, version),
        ).fetchone()[0]
        accounts.append({
            "account_id": method["account_id"], "account_name": method["method_name"],
            "strategy_id": sid, "strategy_version": version,
            "initial_cash": initial, "cash_balance": round(cash_balance, 4),
            "available_cash": round(available_cash, 4),
            "reserved_cash": round(reserved_cash, 4),
            "reserved_exposure": round(reserved_exposure, 4),
            "pending_buy_orders": len(pending_buys),
            "pending_quote_unknown": pending_quote_unknown,
            "market_value": round(market_value, 4) if quote_count == len(positions) else None,
            "equity": round(cash_balance + market_value, 4) if quote_count == len(positions) else None,
            "realized_pnl": round(float(realized or 0), 4),
            "unrealized_pnl": round(unrealized, 4) if quote_count == len(positions) else None,
            "position_count": len(positions), "stale_quote_count": stale_count + pending_quote_unknown,
            "enabled": method["enabled"], "positions": position_items,
        })
    return {"accounts": accounts}
