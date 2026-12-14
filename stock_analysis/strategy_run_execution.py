# -*- coding: utf-8 -*-
"""Manual, run-scoped PAPER_ONLY order queue and next-5m-bar executor.

No background loop and no broker integration. Unknown market metadata or risk inputs
fail closed. A fill can only reference a bar strictly later than its source signal.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import (store, strategy_run_lifecycle, strategy_run_ledger,
               strategy_combo_adapter, strategy_repository, bond_trading_rules)

TZ = ZoneInfo("Asia/Shanghai")
ACTIVE_ORDER_STATES = ("pending", "partially_filled")


def _dt(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed.astimezone(TZ)
    except (TypeError, ValueError):
        return None


def _now(value: datetime | None = None) -> datetime:
    current = value or datetime.now(TZ)
    return current.replace(tzinfo=TZ) if current.tzinfo is None else current.astimezone(TZ)


def _json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False, default=str)


def ensure_schema() -> None:
    # The ledger repository is the sole owner of order/fill/account/event DDL
    # and its forward-only migrations. Execution only requests initialization.
    strategy_run_ledger.ensure_schema()
    from . import strategy_run_signals
    strategy_run_signals.ensure_schema()


def audit_run_execution_state(run_id: str) -> dict[str, Any]:
    """Read-only restart audit; never silently repairs cash or position discrepancies."""
    ensure_schema()
    blockers: list[str] = []
    with store.connect() as conn:
        account = conn.execute(
            """SELECT initial_cash,available_cash,frozen_cash FROM strategy_run_ledger_account
               WHERE run_id=?""", (run_id,)
        ).fetchone()
        if not account:
            return {"run_id": run_id, "ready": False, "blockers": ["独立模拟账户不存在"]}
        initial_cash, available, frozen = float(account[0]), float(account[1]), float(account[2])
        if not math.isfinite(available) or not math.isfinite(frozen) or available < -1e-6 or frozen < -1e-6:
            blockers.append("账户可用资金或冻结资金出现负数/非有限值")
        active = conn.execute(
            """SELECT order_id,quantity,filled,side,payload_json FROM strategy_run_ledger_order
               WHERE run_id=? AND status IN ('pending','partially_filled')""", (run_id,)
        ).fetchall()
        expected_frozen = 0.0
        for order_id, quantity, filled, side, raw in active:
            if side != "BUY":
                continue
            try:
                payload = json.loads(raw or "{}")
                total = float(payload.get("reserved_cash") or 0)
                remaining = float(payload.get("reserved_cash_remaining",
                    total * max(0, int(quantity) - int(filled)) / int(quantity)))
                if total <= 0 or not math.isfinite(remaining) or remaining < 0:
                    raise ValueError("missing reservation")
                expected_frozen += remaining
            except (TypeError, ValueError, json.JSONDecodeError, ZeroDivisionError):
                blockers.append(f"买入委托{order_id}缺少有效冻结资金快照")
        if abs(expected_frozen - frozen) > max(0.02, frozen * 1e-6):
            blockers.append(
                f"冻结资金与未完成买单预留不一致（账面{frozen:.2f}，委托应有{expected_frozen:.2f}）")
        rows = conn.execute(
            """SELECT o.order_id,o.quantity,o.filled,
                      COALESCE(SUM(f.quantity),0)
               FROM strategy_run_ledger_order o
               LEFT JOIN strategy_run_ledger_fill f
                 ON f.run_id=o.run_id AND f.order_id=o.order_id
               WHERE o.run_id=? GROUP BY o.order_id,o.quantity,o.filled""", (run_id,)
        ).fetchall()
        for order_id, quantity, filled, fill_sum in rows:
            if int(filled) != int(fill_sum):
                blockers.append(f"委托{order_id}已成交数量与成交明细不一致")
            if int(filled) < 0 or int(filled) > int(quantity):
                blockers.append(f"委托{order_id}成交数量超出委托范围")
        cash_flow = conn.execute(
            """SELECT COALESCE(SUM(CASE WHEN side='BUY'
                       THEN -(price*quantity+fee)
                       ELSE price*quantity-fee END),0)
               FROM strategy_run_ledger_fill WHERE run_id=?""", (run_id,)
        ).fetchone()[0]
        expected_cash = initial_cash + float(cash_flow)
        if abs((available + frozen) - expected_cash) > max(0.02, abs(expected_cash) * 1e-6):
            blockers.append(
                f"现金余额与初始资金/成交现金流不一致（账面{available+frozen:.2f}，应为{expected_cash:.2f}）")
        position_rows = conn.execute(
            """SELECT p.code,p.quantity,
                      COALESCE(SUM(CASE WHEN f.side='BUY' THEN f.quantity
                                        WHEN f.side='SELL' THEN -f.quantity ELSE 0 END),0)
               FROM strategy_run_ledger_position p
               LEFT JOIN strategy_run_ledger_fill f
                 ON f.run_id=p.run_id AND f.code=p.code
               WHERE p.run_id=? GROUP BY p.code,p.quantity""", (run_id,)
        ).fetchall()
        for position_code, actual_quantity, net_quantity in position_rows:
            if int(actual_quantity) != int(net_quantity or 0):
                blockers.append(
                    f"{position_code}持仓数量与累计买卖成交明细不一致（账面{int(actual_quantity)}，应为{int(net_quantity or 0)}）")
        net_codes = conn.execute(
            """SELECT DISTINCT code FROM strategy_run_ledger_fill WHERE run_id=?
               AND code NOT IN (SELECT code FROM strategy_run_ledger_position WHERE run_id=?)""",
            (run_id, run_id)
        ).fetchall()
        for (position_code,) in net_codes:
            blockers.append(f"{position_code}存在成交明细但缺少持仓账本记录")
    return {"run_id": run_id, "ready": not blockers, "blockers": blockers,
            "available_cash": available, "frozen_cash": frozen,
            "expected_frozen_cash": round(expected_frozen, 2),
            "active_order_count": len(active), "paper_only": True}


def _require_recovery_ready(run_id: str) -> None:
    audit = audit_run_execution_state(run_id)
    if not audit["ready"]:
        raise ValueError("独立账本重启一致性检查失败，已停止撮合：" + "；".join(audit["blockers"]))


def audit_market_data(run_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Inspect actual local SQLite rows for the frozen ten-bond universe."""
    run, _compiled_run = _compiled(run_id)
    ensure_schema()
    current = _now(now)
    items = []
    with store.connect() as conn:
        for item in run["universe"]:
            code = str(item["code"])
            latest = conn.execute(
                """SELECT dt,open,high,low,close,volume,volume_source,volume_unit,
                          volume_mode,volume_period
                   FROM minute_bar WHERE asset='bond' AND code=? AND period IN ('5m','5')
                   ORDER BY dt DESC,CASE WHEN period='5m' THEN 0 ELSE 1 END LIMIT 1""", (code,)
            ).fetchone()
            quote, quote_error = _latest_quote(
                conn, code, current, 90)
            bar_day = str(latest[0])[:10] if latest else current.date().isoformat()
            previous_close = conn.execute(
                """SELECT close,date FROM daily_bar WHERE asset='bond' AND code=? AND date<?
                   ORDER BY date DESC LIMIT 1""", (code, bar_day)
            ).fetchone()
            reasons = []
            if not latest:
                reasons.append("缺少5分钟Bar")
                volume_meta = {"trusted": False, "reason": "缺少5分钟Bar"}
                bar_at = None
            else:
                bar_at = str(latest[0])
                period_meta = str(latest[9] or "").strip()
                volume_meta = store.validate_minute_volume_metadata({
                    "volume_source": latest[6], "volume_unit": latest[7],
                    "volume_mode": latest[8], "volume_period": latest[9],
                }, expected_period=period_meta)
                stamp = _dt(latest[0])
                if stamp is None or stamp > current:
                    reasons.append("5分钟Bar时间戳无效或位于未来")
                elif (current - stamp).total_seconds() > 420:
                    reasons.append("最新5分钟Bar超过420秒")
                try:
                    opn, high, low, close, volume = [float(v) for v in latest[1:6]]
                    if not all(math.isfinite(v) and v > 0 for v in (opn, high, low, close, volume)):
                        reasons.append("最新5分钟Bar价格/成交量异常")
                    elif high < max(opn, close, low) or low > min(opn, close, high):
                        reasons.append("最新5分钟Bar的OHLC关系异常")
                except (TypeError, ValueError):
                    reasons.append("最新5分钟Bar数值字段无效")
                if not volume_meta.get("trusted"):
                    reasons.append(volume_meta.get("reason") or "成交量元数据不可信")
            if quote_error:
                reasons.append(quote_error)
            elif not quote or str(quote.get("trading_status") or "").strip().lower() not in (
                "normal", "trading", "active", "continuous", "正常", "正常交易", "复牌"
            ):
                reasons.append("缺少交易所实时正常交易状态，不能排除停牌/临停")
            if not previous_close or previous_close[0] is None:
                reasons.append("缺少最近日线收盘价参考")
            items.append({
                "code": code, "bar_at": bar_at,
                "bar_volume_metadata": volume_meta,
                "quote_at": quote.get("timestamp") if quote else None,
                "quote_age_seconds": quote.get("age_seconds") if quote else None,
                "trading_status": quote.get("trading_status") if quote else None,
                "market_phase": quote.get("market_phase") if quote else None,
                "previous_daily_close": float(previous_close[0]) if previous_close and previous_close[0] is not None else None,
                "previous_daily_date": previous_close[1] if previous_close else None,
                "reasons": sorted(set(reasons)), "market_data_ready": not reasons,
            })
    ready_count = sum(1 for item in items if item["market_data_ready"])
    return {"run_id": run_id, "universe_count": len(items), "ready_count": ready_count,
            "blocked_count": len(items) - ready_count, "market_data_ready": ready_count == 10,
            "items": items, "paper_only": True,
            "note": "读取当前本地store.db实际行情；不下单、不撮合、不修改数据。"}


def _compiled(run_id: str):
    run = strategy_run_lifecycle.get_run(run_id)
    if run["state"] != "prepared":
        raise ValueError("只有prepared状态运行实例允许创建/处理模拟委托")
    if len(run["universe"]) != 10:
        raise ValueError("运行实例固定标的池必须恰好10只")
    return run, strategy_combo_adapter.compile_four_part_combination(
        run["combination_id"], run["combination_version"], run["selection_run_id"])


def _risk_policy(run: dict[str, Any], compiled) -> dict[str, float]:
    combo = strategy_repository.get_version(run["combination_id"], run["combination_version"])
    definition = ((combo or {}).get("snapshot") or {}).get("definition") or {}
    account = definition.get("account") or {}
    guards = compiled.runtime_guards
    rules = compiled.strategy_set.rules
    stop = getattr(rules, "stop_loss_pct", None)
    # RuleParams stores stop_loss_pct as a ratio (0.012 means 1.2%).
    stop_pct = float(stop) * 100.0 if stop is not None and 0 < float(stop) <= 1 else float(stop or 0)
    policy = {
        "stop_loss_pct": stop_pct,
        "max_trade_loss_pct": float(guards.get("max_trade_loss_pct", 0)),
        "max_single_position_pct": float(guards.get("max_single_position_pct", 0)),
        "max_total_exposure_pct": float(guards.get("max_total_exposure_pct", 0)),
        "max_drawdown_pct": float(guards.get("max_drawdown_pct", 0)),
        "max_quote_age_seconds": float(account.get("max_quote_age_seconds", 90)),
        "max_volume_participation_pct": float(getattr(compiled.strategy_set.account, "max_participation", 0.05)) * 100.0,
        "max_gap_pct": float(account.get("max_gap_pct", 3)),
        "daily_price_limit_pct": float(account.get("daily_price_limit_pct", 20)),
        "max_bar_range_pct": float(account.get("max_bar_range_pct", 20)),
        "min_tick_amount": float(account.get("min_tick_amount", 1000000)),
        "fee_rate": float(account.get("fee_rate", 0.0005)),
        "slippage_bps": float(account.get("slippage_bps", 5)),
        "lot_size": float(getattr(compiled.strategy_set.account, "lot_size", 10)),
    }
    required_positive = ("stop_loss_pct", "max_trade_loss_pct",
                         "max_single_position_pct", "max_total_exposure_pct",
                         "max_drawdown_pct", "max_quote_age_seconds",
                         "max_volume_participation_pct", "max_gap_pct",
                         "min_tick_amount", "lot_size", "daily_price_limit_pct",
                         "max_bar_range_pct")
    if any(not math.isfinite(policy[k]) or policy[k] <= 0 for k in required_positive):
        raise ValueError("组合风控策略缺少有效风险参数，已失败关闭")
    if policy["max_trade_loss_pct"] > 2:
        raise ValueError("组合单笔风险上限不能超过2%")
    if not math.isfinite(policy["fee_rate"]) or policy["fee_rate"] < 0:
        raise ValueError("模拟交易费用率配置无效")
    if not math.isfinite(policy["slippage_bps"]) or policy["slippage_bps"] < 0:
        raise ValueError("模拟交易滑点配置无效")
    return policy


def _latest_quote(conn, code: str, now: datetime, max_age: float):
    row = conn.execute(
        """SELECT ts,price,amount,volume,trading_status,market_phase,best_bid,best_ask
           FROM market_tick WHERE code=? ORDER BY ts DESC LIMIT 1""", (code,)
    ).fetchone()
    if not row:
        return None, "实时行情缺失"
    stamp = _dt(row[0])
    if stamp is None:
        return None, "实时行情时间戳无效"
    age = (now - stamp).total_seconds()
    if age < 0 or age > max_age:
        return None, "实时行情过期或时间位于未来"
    try:
        price, amount = float(row[1]), float(row[2])
    except (TypeError, ValueError):
        return None, "实时行情价格/成交额缺失"
    try:
        tick_volume = float(row[3])
    except (TypeError, ValueError):
        tick_volume = float("nan")
    if (not math.isfinite(price) or price <= 0 or not math.isfinite(amount) or amount <= 0
            or not math.isfinite(tick_volume) or tick_volume <= 0):
        return None, "实时行情价格/成交额/成交量异常，可能无有效交易或停牌"
    return {"timestamp": str(row[0]), "price": price, "amount": amount,
            "volume": tick_volume, "trading_status": row[4],
            "market_phase": row[5], "best_bid": row[6], "best_ask": row[7],
            "age_seconds": age}, None


def _event_blockers(conn, code: str, now: datetime) -> list[str]:
    reasons = []
    profile = conn.execute(
        "SELECT status,expire_date,delist_date FROM bond_profile WHERE code=?", (code,)
    ).fetchone()
    if profile:
        status, expiry, delist = profile
        if str(status or "").lower() in {"delisted", "suspended", "停牌", "退市"}:
            reasons.append("转债档案状态为退市/停牌")
        for value, label in ((expiry, "到期"), (delist, "退市")):
            if value:
                try:
                    days = (datetime.fromisoformat(str(value)[:10]).date() - now.date()).days
                    if days <= 20:
                        reasons.append(f"距离{label}不超过20天")
                except ValueError:
                    reasons.append(f"{label}日期字段异常")
    rows = conn.execute(
        """SELECT event_type,event_status,effective_date,last_trade_date
           FROM bond_profile_event_history WHERE code=?
           ORDER BY observed_at DESC LIMIT 30""", (code,)
    ).fetchall()
    for event_type, status, effective, last_trade in rows:
        label = f"{event_type or ''} {status or ''}".lower()
        if any(word in label for word in ("强赎", "赎回", "回售", "redeem", "putback")):
            reasons.append("存在强赎/赎回/回售相关公告，需人工核验")
            break
        for value in (effective, last_trade):
            if value:
                try:
                    if (datetime.fromisoformat(str(value)[:10]).date() - now.date()).days <= 3:
                        reasons.append("临近公告生效日/最后交易日")
                        break
                except ValueError:
                    reasons.append("风险事件日期字段异常")
    return sorted(set(reasons))


def _bar_market_blockers(conn, code: str, bar_at: str, opn: float,
                         high: float, low: float, close: float,
                         policy: dict[str, float]) -> list[str]:
    """Conservative halt/limit/abnormal-price checks using stored market evidence."""
    reasons: list[str] = []
    tolerance = max(0.0001, opn * 0.0001)
    if max(opn, high, low, close) - min(opn, high, low, close) <= tolerance:
        reasons.append("5分钟Bar为单一价格，可能处于停牌或涨跌停封板状态")
    day = str(bar_at)[:10]
    prior = conn.execute(
        """SELECT close FROM daily_bar WHERE asset='bond' AND code=? AND date<?
           ORDER BY date DESC LIMIT 1""", (code, day)
    ).fetchone()
    profile = conn.execute(
        "SELECT listing_date FROM bond_profile WHERE code=?", (code,)
    ).fetchone()
    listing_day = bool(profile and profile[0] and str(profile[0])[:10] == day)
    if not prior or prior[0] is None or not math.isfinite(float(prior[0])) or float(prior[0]) <= 0:
        reasons.append("缺少前一交易日收盘价，无法确认涨跌停价格边界")
    elif not listing_day:
        prev_close = float(prior[0])
        limit_pct = float(policy.get("daily_price_limit_pct", 20.0))
        upper, lower = prev_close * (1 + limit_pct / 100), prev_close * (1 - limit_pct / 100)
        if high >= upper * 0.999 or low <= lower * 1.001:
            reasons.append("5分钟Bar触及或接近当日涨跌停边界，阻断模拟成交")
        if (high - low) / prev_close * 100 > float(policy.get("max_bar_range_pct", 20.0)):
            reasons.append("5分钟Bar振幅异常，超过风险阈值")
    return reasons


def _trading_rule_blockers(conn, run_id: str, code: str, side: str,
                           bar_dt: datetime, price: float, quantity: int,
                           quote: dict[str, Any] | None) -> list[str]:
    profile = conn.execute(
        "SELECT listing_date FROM bond_profile WHERE code=?", (code,)
    ).fetchone()
    listing_date = None
    if profile and profile[0]:
        try:
            listing_date = datetime.fromisoformat(str(profile[0])[:10]).date()
        except ValueError:
            pass
    previous = conn.execute(
        """SELECT close FROM daily_bar WHERE asset='bond' AND code=? AND date<?
           ORDER BY date DESC LIMIT 1""", (code, bar_dt.date().isoformat())
    ).fetchone()
    available_quantity = None
    if side == "SELL":
        position = conn.execute(
            """SELECT quantity FROM strategy_run_ledger_position
               WHERE run_id=? AND code=? AND status='open'""", (run_id, code)
        ).fetchone()
        available_quantity = int(position[0]) if position else 0
    context = bond_trading_rules.RuleContext(
        code=code, side=side.lower(), trade_date=bar_dt.date(),
        listing_date=listing_date, price=price, quantity=quantity,
        available_quantity=available_quantity, previous_close=previous[0] if previous else None,
        market_phase=(quote or {}).get("market_phase"),
        latest_price=(quote or {}).get("price"),
        best_bid=(quote or {}).get("best_bid"), best_ask=(quote or {}).get("best_ask"),
        trading_status=(quote or {}).get("trading_status") or "unknown",
    )
    result = bond_trading_rules.evaluate_order_rules(context)
    if result["allowed"]:
        return []
    return sorted(set(result.get("blockers", []) + result.get("missing_fields", [])))


def _record_reject(run_id: str, code: str, signal_id: str, reasons: list[str],
                   occurred_at: str, conn=None) -> None:
    event_id = hashlib.sha256(f"{run_id}|{signal_id}|risk_reject".encode()).hexdigest()
    payload = {"signal_id": signal_id, "reasons": reasons, "paper_only": True}
    if conn is not None:
        conn.execute(
            """INSERT OR IGNORE INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?,'ORDER_RISK_REJECTED',?,?)""",
            (event_id, run_id, occurred_at, code, _json(payload)))
        return
    strategy_run_ledger.record_event(
        run_id, "ORDER_RISK_REJECTED", payload, code=code,
        occurred_at=occurred_at, event_id=event_id)


def _queue_sell(run_id: str, signal: dict[str, Any]) -> dict[str, Any]:
    order_id = hashlib.sha256(f"{run_id}|{signal['signal_id']}|order".encode()).hexdigest()
    payload = {"signal_id": signal["signal_id"], "eligible_after_bar": signal["bar_timestamp"],
               "strategy_version": signal["strategy_version"], "paper_only": True}
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = conn.execute(
            "SELECT 1 FROM strategy_run_ledger_account WHERE run_id=?", (run_id,)).fetchone()
        if not account:
            conn.rollback()
            raise ValueError("运行实例的独立模拟账户不存在")
        pos = conn.execute(
            """SELECT quantity,status FROM strategy_run_ledger_position
               WHERE run_id=? AND code=?""", (run_id, signal["code"])).fetchone()
        if not pos or pos[1] != "open" or int(pos[0]) <= 0:
            conn.commit()
            return {"queued": False, "reason": "无该运行实例可卖持仓"}
        exists = conn.execute(
            "SELECT order_id FROM strategy_run_ledger_order WHERE run_id=? AND signal_id=?",
            (run_id, signal["signal_id"])).fetchone()
        if exists:
            conn.commit()
            return {"queued": False, "reason": "该信号已生成委托", "order_id": exists[0]}
        pending = conn.execute(
            """SELECT order_id FROM strategy_run_ledger_order
               WHERE run_id=? AND code=? AND side='SELL'
                 AND status IN ('pending','partially_filled') LIMIT 1""",
            (run_id, signal["code"])).fetchone()
        if pending:
            conn.commit()
            return {"queued": False, "reason": "已有未完成SELL委托", "order_id": pending[0]}
        conn.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,
                payload_json,signal_id) VALUES(?,?,?,'SELL','pending',?,0,?,?,?,?)""",
            (run_id, order_id, signal["code"], int(pos[0]), signal["bar_timestamp"],
             _now().isoformat(), _json(payload), signal["signal_id"]))
        conn.execute(
            """INSERT INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?,'SELL_ORDER_QUEUED',?,?)""",
            (order_id, run_id, signal["bar_timestamp"], signal["code"], _json(payload)))
        conn.commit()
    return {"queued": True, "order_id": order_id, "run_id": run_id, "paper_only": True}


def queue_confirmed_signals(run_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Move confirmed signals to run-scoped order queues after backend risk checks."""
    run, compiled = _compiled(run_id)
    policy = _risk_policy(run, compiled)
    ensure_schema()
    _require_recovery_ready(run_id)
    current = _now(now)
    conn = store.connect()
    rows = conn.execute(
        """SELECT signal_id,code,bar_timestamp,strategy_version,side,indicators_json
           FROM strategy_run_signal WHERE run_id=? AND status='confirmed'
           ORDER BY bar_timestamp,code""", (run_id,)
    ).fetchall()
    queued, rejected, skipped = [], [], []
    try:
        for row in rows:
            signal_id, code, signal_at, version, side, indicators_json = row
            exists = conn.execute(
                "SELECT order_id FROM strategy_run_ledger_order WHERE run_id=? AND signal_id=?",
                (run_id, signal_id)).fetchone()
            if exists:
                skipped.append({"signal_id": signal_id, "order_id": exists[0]})
                continue
            if str(side).upper() == "SELL":
                result = _queue_sell(run_id, {"signal_id": signal_id, "code": code,
                    "bar_timestamp": signal_at, "strategy_version": version})
                (queued if result.get("queued") else skipped).append(
                    {"signal_id": signal_id, **result})
                continue
            # Serialize the complete BUY preflight and insert under one SQLite write lock.
            conn.execute("BEGIN IMMEDIATE")
            active_buy = conn.execute(
                """SELECT order_id FROM strategy_run_ledger_order
                   WHERE run_id=? AND code=? AND side='BUY'
                     AND status IN ('pending','partially_filled') LIMIT 1""",
                (run_id, code)).fetchone()
            if active_buy:
                skipped.append({"signal_id": signal_id, "reason": "该转债已有未完成BUY委托",
                                "order_id": active_buy[0]})
                conn.commit()
                continue
            reasons = []
            quote, quote_error = _latest_quote(conn, code, current, policy["max_quote_age_seconds"])
            if quote_error:
                reasons.append(quote_error)
            reasons.extend(_event_blockers(conn, code, current))
            if not quote:
                reasons.append("无法计算拟买数量及风险预算")
            else:
                account_row = conn.execute(
                    """SELECT available_cash,frozen_cash,peak_equity
                       FROM strategy_run_ledger_account WHERE run_id=?""", (run_id,)
                ).fetchone()
                if not account_row:
                    raise ValueError("运行实例的独立模拟账户不存在")
                account = {"available_cash": float(account_row[0]),
                           "frozen_cash": float(account_row[1]),
                           "peak_equity": float(account_row[2])}
                positions = [
                    {"code": p[0], "quantity": int(p[1]), "avg_price": float(p[2]),
                     "amount": float(p[3]), "status": p[4]}
                    for p in conn.execute(
                        """SELECT code,quantity,avg_price,amount,status
                           FROM strategy_run_ledger_position WHERE run_id=?""", (run_id,)
                    ).fetchall()
                ]
                exposure = 0.0
                current_single_exposure = 0.0
                market_value = 0.0
                for position in positions:
                    if position["status"] != "open":
                        continue
                    position_quote, position_quote_error = _latest_quote(
                        conn, position["code"], current, policy["max_quote_age_seconds"])
                    if position_quote_error:
                        reasons.append(f"{position['code']}持仓估值行情不可用：{position_quote_error}")
                        continue
                    marked_value = float(position["quantity"]) * float(position_quote["price"])
                    market_value += marked_value
                    exposure += marked_value
                    if position["code"] == code:
                        current_single_exposure += marked_value
                pending_rows = conn.execute(
                    """SELECT payload_json FROM strategy_run_ledger_order
                       WHERE run_id=? AND side='BUY'
                         AND status IN ('pending','partially_filled')""", (run_id,)
                ).fetchall()
                pending_notional = 0.0
                for pending_row in pending_rows:
                    try:
                        pending_notional += float(json.loads(pending_row[0] or "{}").get("target_notional") or 0) * (1 + policy["fee_rate"])
                    except (TypeError, ValueError, json.JSONDecodeError):
                        reasons.append("存在无法核算金额的未完成买入委托")
                exposure += pending_notional
                # Pending BUY amounts have already been transferred to frozen_cash.
                effective_cash = max(0.0, float(account["available_cash"]))
                equity = float(account["available_cash"]) + float(account["frozen_cash"]) + market_value
                peak_equity = max(float(account["peak_equity"]), equity)
                conn.execute(
                    "UPDATE strategy_run_ledger_account SET peak_equity=? WHERE run_id=?",
                    (peak_equity, run_id))
                if equity <= 0:
                    reasons.append("账户权益无效")
                else:
                    max_notional = equity * policy["max_single_position_pct"] / 100
                    risk_notional = equity * policy["max_trade_loss_pct"] / policy["stop_loss_pct"]
                    notional = min(max_notional, risk_notional, effective_cash)
                    lot = int(policy["lot_size"])
                    quantity = int(notional / (quote["price"] * (1 + policy["fee_rate"])) / lot) * lot
                    notional = quantity * quote["price"]
                    if quantity <= 0:
                        reasons.append("可用资金/风险预算不足一个交易单位")
                    risk = strategy_run_ledger.evaluate_order_risk(
                        equity=equity, available_cash=effective_cash,
                        current_exposure=exposure, proposed_notional=notional,
                        stop_loss_pct=policy["stop_loss_pct"],
                        max_single_position_pct=policy["max_single_position_pct"],
                        max_total_exposure_pct=policy["max_total_exposure_pct"],
                        max_trade_loss_pct=policy["max_trade_loss_pct"],
                        current_drawdown_pct=max(0.0, (peak_equity-equity)
                                                 / peak_equity * 100) if peak_equity > 0 else 100.0,
                        max_drawdown_pct=policy["max_drawdown_pct"],
                        quote_age_seconds=quote["age_seconds"],
                        max_quote_age_seconds=policy["max_quote_age_seconds"],
                        current_single_exposure=current_single_exposure)
                    reasons.extend(risk["reasons"])
                    if quote["amount"] < policy["min_tick_amount"]:
                        reasons.append("实时成交额低于策略流动性下限")
                    if not reasons:
                        order_id = hashlib.sha256(f"{run_id}|{signal_id}|order".encode()).hexdigest()
                        reserved_cash = notional * (1 + policy["fee_rate"])
                        if reserved_cash > effective_cash + 1e-6:
                            reasons.append("含费用的买入资金预留超过可用资金")
                        else:
                            payload = {"signal_id": signal_id, "eligible_after_bar": signal_at,
                                "strategy_version": version, "target_notional": notional,
                                "reserved_cash": reserved_cash,
                                "stop_loss_pct": policy["stop_loss_pct"], "risk": risk,
                                "policy": policy, "paper_only": True}
                            inserted = conn.execute(
                                """INSERT OR IGNORE INTO strategy_run_ledger_order
                                   (run_id,order_id,code,side,status,quantity,filled,signal_at,
                                    updated_at,payload_json,signal_id)
                                   VALUES(?,?,?,'BUY','pending',?,0,?,?,?,?)""",
                                (run_id, order_id, code, quantity, signal_at,
                                 current.isoformat(), _json(payload), signal_id)).rowcount
                            if inserted:
                                conn.execute(
                                    """UPDATE strategy_run_ledger_account
                                       SET available_cash=available_cash-?,
                                           frozen_cash=frozen_cash+?,updated_at=?
                                       WHERE run_id=?""",
                                    (reserved_cash, reserved_cash, current.isoformat(), run_id))
                                conn.execute(
                                    """INSERT OR IGNORE INTO strategy_run_ledger_event
                                       (event_id,run_id,occurred_at,event_type,code,payload_json)
                                       VALUES(?,?,?,'BUY_ORDER_QUEUED',?,?)""",
                                    (order_id, run_id, signal_at, code, _json(payload)))
                                conn.commit()
                                queued.append({"signal_id": signal_id, "order_id": order_id,
                                               "code": code, "side": "BUY", "quantity": quantity})
                            else:
                                conn.commit()
                                skipped.append({"signal_id": signal_id, "reason": "委托幂等键已存在"})
            if reasons:
                _record_reject(run_id, code, signal_id, sorted(set(reasons)), signal_at, conn=conn)
                conn.commit()
                rejected.append({"signal_id": signal_id, "code": code,
                                 "reasons": sorted(set(reasons))})
        return {"run_id": run_id, "queued": queued, "rejected": rejected,
                "skipped": skipped, "execution_connected": False, "paper_only": True}
    except Exception:
        conn.rollback()
        raise
    # 注意：store.connect() 是线程本地的，连接生命周期由 store 统一管理，
    # 此处不做显式关闭（2026-12-12 修复：原悬空 finally: 块只有注释导致
    # IndentationError，整个模块无法导入）。


def _next_bar(conn, code: str, signal_at: str):
    # Do not compare raw timestamp strings: stored naive datetimes and ISO offsets
    # have different lexical order. Normalize in Python and enforce strict >.
    signal_dt = _dt(signal_at)
    if signal_dt is None:
        return None
    rows = conn.execute(
        """SELECT dt,open,high,low,close,volume,volume_source,volume_unit,
                  volume_mode,volume_period
           FROM minute_bar WHERE asset='bond' AND code=? AND period IN ('5m','5')
             AND dt>=? ORDER BY dt ASC,CASE WHEN period='5m' THEN 0 ELSE 1 END LIMIT 2000""",
        (code, signal_dt.date().isoformat(),)
    ).fetchall()
    for row in rows:
        candidate_dt = _dt(row[0])
        if candidate_dt is not None and candidate_dt > signal_dt:
            return row
    return None


def _mark_bar_attempt(run_id: str, order_id: str, payload: dict[str, Any], bar_end: str) -> None:
    payload["last_processed_bar"] = bar_end
    with store.connect() as conn:
        # A stale matching worker must never overwrite a concurrently cancelled,
        # expired, or filled order (including its terminal audit payload).
        conn.execute(
            """UPDATE strategy_run_ledger_order SET payload_json=?,updated_at=?
               WHERE run_id=? AND order_id=?
                 AND status IN ('pending','partially_filled')""",
            (_json(payload), _now().isoformat(), run_id, order_id))


def process_pending_orders(run_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Attempt the first eligible subsequent 5m bar for each pending order."""
    run, compiled = _compiled(run_id)
    policy = _risk_policy(run, compiled)
    ensure_schema()
    _require_recovery_ready(run_id)
    current = _now(now)
    conn = store.connect()
    orders = strategy_run_ledger.list_orders(run_id, limit=1000)
    outcomes = []
    for order in orders:
        if order["status"] not in ACTIVE_ORDER_STATES:
            continue
        payload = order["payload"]
        signal_at = payload.get("last_processed_bar") or payload.get("eligible_after_bar") or order["signal_at"]
        signal_dt = _dt(order["signal_at"])
        valid_minutes = int(getattr(compiled.strategy_set.account, "order_valid_minutes", 10))
        if signal_dt is None or (current - signal_dt).total_seconds() > valid_minutes * 60:
            expired = False
            resolved_status = "missing"
            with store.connect() as write_conn:
                write_conn.execute("BEGIN IMMEDIATE")
                current_order = write_conn.execute(
                    """SELECT status,quantity,filled,payload_json FROM strategy_run_ledger_order
                       WHERE run_id=? AND order_id=?""", (run_id, order["order_id"])).fetchone()
                if current_order:
                    resolved_status = str(current_order[0])
                if current_order and current_order[0] in ACTIVE_ORDER_STATES:
                    order_payload = json.loads(current_order[3] or "{}")
                    released = _release_reserved_cash(write_conn, run_id,
                        int(current_order[1]), int(current_order[2]), order_payload)
                    order_payload["expire_reason"] = "超过策略委托有效期"
                    order_payload["released_cash"] = released
                    write_conn.execute(
                        """UPDATE strategy_run_ledger_order SET status='expired',updated_at=?,
                           payload_json=? WHERE run_id=? AND order_id=?
                             AND status IN ('pending','partially_filled')""",
                        (current.isoformat(), _json(order_payload), run_id, order["order_id"]))
                    expired = write_conn.execute("SELECT changes()").fetchone()[0] == 1
                    if expired:
                        resolved_status = "expired"
                        write_conn.execute(
                            """INSERT OR IGNORE INTO strategy_run_ledger_event
                               (event_id,run_id,occurred_at,event_type,code,payload_json)
                               VALUES(?,?,?,'ORDER_EXPIRED',?,?)""",
                            (hashlib.sha256(f"{run_id}|{order['order_id']}|expired".encode()).hexdigest(),
                             run_id, current.isoformat(), order["code"],
                             _json({"order_id": order["order_id"], "valid_minutes": valid_minutes,
                                    "released_cash": released, "paper_only": True})))
                write_conn.commit()
            if expired:
                outcomes.append({"order_id": order["order_id"], "status": "expired",
                                 "reason": "超过策略委托有效期"})
            else:
                outcomes.append({
                    "order_id": order["order_id"], "status": resolved_status,
                    "reason": "委托已在并发处理期间进入终态或不存在",
                })
            continue
        bar = _next_bar(conn, order["code"], signal_at)
        if not bar:
            outcomes.append({"order_id": order["order_id"], "status": "pending",
                             "reason": "尚无信号确认之后的下一根5分钟Bar"})
            continue
        dt, opn, high, low, close, volume, source, unit, mode, period = bar
        bar_dt = _dt(dt)
        if not bar_dt or bar_dt > current:
            outcomes.append({"order_id": order["order_id"], "status": "pending",
                             "reason": "下一根Bar尚未完成或时间戳异常"})
            continue
        try:
            opn, high, low, close, volume = map(float, (opn, high, low, close, volume))
        except (TypeError, ValueError):
            opn = high = low = close = volume = float("nan")
        reasons = []
        quote, quote_error = _latest_quote(conn, order["code"], current,
                                           policy["max_quote_age_seconds"])
        if quote_error:
            reasons.append(quote_error)
        elif quote and quote["amount"] < policy["min_tick_amount"]:
            reasons.append("撮合时最新成交额低于策略流动性下限")
        if order["side"] == "BUY":
            reasons.extend(_event_blockers(conn, order["code"], current))
        if not all(math.isfinite(v) and v > 0 for v in (opn, high, low, close)):
            reasons.append("下一Bar OHLC异常")
        elif high < max(opn, close, low) or low > min(opn, close, high):
            reasons.append("下一Bar OHLC关系异常")
        if not math.isfinite(volume) or volume <= 0:
            reasons.append("下一Bar成交量缺失或异常")
        # Reuse the repository's canonical source/unit/mode/period trust gate.
        if str(period or "").strip() not in {"5", "5m"}:
            volume_meta = {"trusted": False, "reason": "成交量周期元数据不是5分钟"}
        else:
            # fetch_bond_minute records source period as "5"; the local table key is "5m".
            volume_meta = store.validate_minute_volume_metadata({
                "volume_source": source, "volume_unit": unit,
                "volume_mode": mode, "volume_period": period,
            }, expected_period=str(period).strip())
        if not volume_meta.get("trusted"):
            reasons.append(volume_meta.get("reason") or "成交量元数据不可信")
        reasons.extend(_bar_market_blockers(
            conn, order["code"], str(dt), opn, high, low, close, policy))
        if quote and (quote["price"] > high * (1 + policy["max_gap_pct"] / 100)
                      or quote["price"] < low * (1 - policy["max_gap_pct"] / 100)):
            reasons.append("最新Tick价格明显偏离可执行Bar区间，疑似行情跳变")
        if str(order["side"]) == "BUY":
            previous = conn.execute(
                """SELECT close FROM minute_bar WHERE asset='bond' AND code=?
                   AND period IN ('5m','5') AND dt<? ORDER BY dt DESC,CASE WHEN period='5m' THEN 0 ELSE 1 END LIMIT 1""",
                (order["code"], dt)).fetchone()
            if previous and float(previous[0]) > 0:
                gap = abs(opn / float(previous[0]) - 1) * 100
                if gap > policy["max_gap_pct"]:
                    reasons.append("下一Bar开盘跳空超过策略阈值")
        if reasons:
            _mark_bar_attempt(run_id, order["order_id"], payload, str(dt))
            strategy_run_ledger.record_event(run_id, "ORDER_EXECUTION_BLOCKED",
                {"order_id": order["order_id"], "bar_end": str(dt), "reasons": reasons,
                 "paper_only": True}, code=order["code"],
                occurred_at=str(dt), event_id=hashlib.sha256(
                    f"{run_id}|{order['order_id']}|{dt}|blocked".encode()).hexdigest())
            outcomes.append({"order_id": order["order_id"], "status": "pending",
                             "bar_end": str(dt), "reason": reasons})
            continue
        # Liquidity participation is measured only after unit/mode validation.
        lot = int(policy["lot_size"])
        # Trusted metadata currently defines volume as hands per 5m bar.
        volume_quantity = volume * lot
        max_fill = int(volume_quantity * policy["max_volume_participation_pct"] / 100)
        max_fill = max_fill // lot * lot
        remaining = order["quantity"] - order["filled"]
        fill_capacity = min(remaining, max_fill)
        venue = bond_trading_rules.resolve_exchange(order["code"])
        if (order["side"] == "SELL" and venue == "SZSE"
                and fill_capacity >= remaining):
            # SZSE permits an odd-lot sell only when liquidating the entire residual position.
            fill_qty = remaining
        else:
            fill_qty = fill_capacity // lot * lot
        if fill_qty <= 0:
            _mark_bar_attempt(run_id, order["order_id"], payload, str(dt))
            outcomes.append({"order_id": order["order_id"], "status": "pending",
                             "bar_end": str(dt), "reason": "成交量参与率不足一个交易单位"})
            continue
        slip = policy["slippage_bps"] / 10000
        price = opn * (1 + slip if order["side"] == "BUY" else 1 - slip)
        price = min(high, max(low, price))
        price = float(bond_trading_rules.round_to_tick(price))
        rule_reasons = _trading_rule_blockers(
            conn, run_id, order["code"], order["side"], bar_dt, price, fill_qty, quote)
        if rule_reasons:
            _mark_bar_attempt(run_id, order["order_id"], payload, str(dt))
            strategy_run_ledger.record_event(
                run_id, "ORDER_EXECUTION_BLOCKED",
                {"order_id": order["order_id"], "bar_end": str(dt),
                 "reasons": rule_reasons, "stage": "exchange_trading_rules",
                 "paper_only": True}, code=order["code"], occurred_at=str(dt),
                event_id=hashlib.sha256(
                    f"{run_id}|{order['order_id']}|{dt}|exchange_rules".encode()).hexdigest())
            outcomes.append({"order_id": order["order_id"], "status": "pending",
                             "bar_end": str(dt), "reason": rule_reasons})
            continue
        fee = price * fill_qty * policy["fee_rate"]
        fill_id = hashlib.sha256(
            f"{run_id}|{order['order_id']}|{dt}|{fill_qty}|{price:.8f}".encode()).hexdigest()
        fill_record = {
            "fill_id": fill_id, "order_id": order["order_id"], "code": order["code"],
            "side": order["side"], "quantity": fill_qty, "price": price, "fee": fee,
            "bar_end": str(dt), "slippage_bps": policy["slippage_bps"],
            "volume_participation_pct": fill_qty / volume_quantity * 100, "paper_only": True}
        if order["side"] == "BUY":
            position_prices = {}
            for position in strategy_run_ledger.list_positions(run_id):
                position_quote, position_error = _latest_quote(
                    conn, position["code"], current, policy["max_quote_age_seconds"])
                if position_error:
                    position_prices[position["code"]] = None
                else:
                    position_prices[position["code"]] = position_quote["price"]
            fill_record["_risk_context"] = {
                "policy": policy, "stop_loss_pct": policy["stop_loss_pct"],
                "position_prices": position_prices,
                "quote_age_seconds": quote["age_seconds"],
            }
        try:
            result = strategy_run_ledger.record_fill(run_id, fill_record)
        except ValueError as exc:
            reason = str(exc)
            _mark_bar_attempt(run_id, order["order_id"], payload, str(dt))
            strategy_run_ledger.record_event(
                run_id, "ORDER_EXECUTION_BLOCKED",
                {"order_id": order["order_id"], "bar_end": str(dt),
                 "reasons": [reason], "stage": "atomic_fill_risk_recheck",
                 "paper_only": True}, code=order["code"], occurred_at=str(dt),
                event_id=hashlib.sha256(
                    f"{run_id}|{order['order_id']}|{dt}|fill_recheck".encode()).hexdigest())
            outcomes.append({"order_id": order["order_id"], "status": "pending",
                             "bar_end": str(dt), "reason": [reason]})
            continue
        # record_fill atomically stores the consumed Bar cursor with the fill.
        outcomes.append({"order_id": order["order_id"], "bar_end": str(dt),
                         "fill_quantity": fill_qty, **result})
    return {"run_id": run_id, "outcomes": outcomes,
            "execution_connected": False, "paper_only": True,
            "note": "人工触发的单轮模拟撮合；没有后台循环或券商连接。"}


def _release_reserved_cash(conn, run_id: str, quantity: int, filled: int,
                         payload: dict[str, Any]) -> float:
    """Release the unfilled BUY reservation while holding the caller's write transaction."""
    reserved_total = float(payload.get("reserved_cash") or 0)
    if quantity <= 0 or reserved_total <= 0:
        payload["reserved_cash_remaining"] = 0.0
        return 0.0
    remaining = max(0.0, reserved_total * max(0, quantity - filled) / quantity)
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id=?",
        (run_id,)).fetchone()
    if not account:
        raise ValueError("运行实例的独立模拟账户不存在")
    if remaining > float(account[1]) + 1e-6:
        raise ValueError("冻结资金账本与未完成委托预留金额不一致，拒绝释放")
    release = remaining
    conn.execute(
        """UPDATE strategy_run_ledger_account SET available_cash=available_cash+?,
           frozen_cash=frozen_cash-?,updated_at=? WHERE run_id=?""",
        (release, release, _now().isoformat(), run_id))
    payload["reserved_cash_remaining"] = 0.0
    return release


def cancel_order(run_id: str, order_id: str, reason: str = "operator_cancel") -> dict[str, Any]:
    ensure_schema()
    _require_recovery_ready(run_id)
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT status,code,payload_json,quantity,filled FROM strategy_run_ledger_order
               WHERE run_id=? AND order_id=?""", (run_id, order_id)).fetchone()
        if not row:
            raise KeyError("委托不存在")
        payload = json.loads(row[2] or "{}")
        if row[0] == "cancelled":
            # A retried cancellation with the same intent is a no-op. A different
            # reason reusing the already-consumed cancellation is a conflict.
            if payload.get("cancel_reason") != str(reason):
                raise ValueError("撤单幂等冲突：委托已使用不同撤单原因结束")
            conn.commit()
            return {"run_id": run_id, "order_id": order_id,
                    "status": "cancelled", "paper_only": True}
        if row[0] not in ACTIVE_ORDER_STATES:
            raise ValueError("只有未完成委托允许撤单")
        released = _release_reserved_cash(conn, run_id, int(row[3]), int(row[4]), payload) if row[1] and payload.get("reserved_cash") else 0.0
        payload["cancel_reason"] = str(reason)
        payload["released_cash"] = released
        conn.execute(
            """UPDATE strategy_run_ledger_order SET status='cancelled',updated_at=?,
               payload_json=? WHERE run_id=? AND order_id=?""",
            (_now().isoformat(), _json(payload), run_id, order_id))
        conn.execute(
            """INSERT INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?,'ORDER_CANCELLED',?,?)""",
            (hashlib.sha256(f"{run_id}|{order_id}|cancel".encode()).hexdigest(),
             run_id, _now().isoformat(), row[1], _json(payload)))
        conn.commit()
    return {"run_id": run_id, "order_id": order_id, "status": "cancelled", "paper_only": True}
