# -*- coding: utf-8 -*-
"""融合策略模拟交易引擎：只扫描已批准策略并生成模拟待执行委托。"""
from __future__ import annotations

import json
import hashlib
import math
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from . import bonds, fusion_live, store, strategy_fusion
from .log import get_logger

log = get_logger("fusion_paper_engine")


def _trading_elapsed_minutes(start: datetime, end: datetime) -> float:
    """只累计A股连续竞价时段内的分钟数，午休/周末/节假日不计入行情延迟。"""
    start = store._exchange_local_datetime(start)
    end = store._exchange_local_datetime(end)
    if end <= start:
        return 0.0
    from datetime import time as clock_time
    total_seconds = 0.0
    day = start.date()
    while day <= end.date():
        if store.is_trading_day(day):
            for session_start, session_end in (
                (clock_time(9, 30), clock_time(11, 30)),
                (clock_time(13, 0), clock_time(15, 0)),
            ):
                left = datetime.combine(day, session_start, tzinfo=start.tzinfo)
                right = datetime.combine(day, session_end, tzinfo=start.tzinfo)
                overlap_start = max(start, left)
                overlap_end = min(end, right)
                if overlap_end > overlap_start:
                    total_seconds += (overlap_end - overlap_start).total_seconds()
        day += timedelta(days=1)
    return total_seconds / 60.0


def growth_index_market_gate(include_bars: bool = False, now: datetime | None = None) -> dict:
    """读取创业板指数已落库15m/5m行情；新鲜度按交易时段计算，午休不误报。"""
    from .paper_market_regime import evaluate_growth_index_regime

    try:
        current = store._exchange_local_datetime(now)
        cutoff = current.replace(tzinfo=None)
        index_15m = bonds.fetch_index_kline("399006", "15")
        index_5m = bonds.fetch_index_kline("399006", "5")

        def completed(frame, minutes):
            if frame is None or frame.empty or "datetime" not in frame:
                return frame
            data = frame.copy()
            data["datetime"] = pd.to_datetime(data["datetime"], errors="coerce")
            data = data.dropna(subset=["datetime"])
            return data[data["datetime"] + pd.Timedelta(minutes=minutes) <= cutoff]

        index_15m = completed(index_15m, 15)
        index_5m = completed(index_5m, 5)
        result = evaluate_growth_index_regime(index_15m, index_5m)
        latest_at = (result.get("index_15m") or {}).get("datetime")
        if result.get("available") and latest_at:
            stamp = pd.Timestamp(latest_at)
            bar_start = stamp.to_pydatetime()
            if bar_start.tzinfo is None:
                bar_start = bar_start.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            bar_end = bar_start + timedelta(minutes=15)
            age_minutes = _trading_elapsed_minutes(bar_end, current)
            result["index_15m"]["age_minutes"] = round(age_minutes, 2)
            result["index_15m"]["freshness_checked_at"] = current.isoformat()
            # 仅在连续竞价时段检查延迟。午休、收盘后、周末和节假日不累计行情年龄；
            # 但交易日开盘后必须有当日已完成Bar，不能把上一交易日收盘状态当成盘中实时环境。
            if store.is_trading_time(current) and bar_start.date() != current.date():
                result["available"] = False
                result["buy_environment"] = False
                result["risk_off"] = False
                result["reason"] = "创业板指数当日15分钟行情尚未形成或未更新，禁止新开仓"
            elif store.is_trading_time(current) and age_minutes > 30:
                result["available"] = False
                result["buy_environment"] = False
                result["risk_off"] = False
                result["reason"] = f"创业板指数15分钟行情已陈旧（交易时段累计{age_minutes:.1f}分钟），禁止新开仓"
        result["index_code"] = "399006"
        result["index_name"] = "创业板指"
        result["market_time"] = current.isoformat()
        result["market_open"] = store.is_trading_time(current)
        if include_bars:
            result["_bars_15m"] = index_15m
            result["_bars_5m"] = index_5m
        return result
    except Exception as exc:
        log.warning("创业板指数市场闸门读取失败: %s", exc)
        return {
            "available": False, "buy_environment": False, "risk_off": False,
            "five_minute_warning": False, "index_code": "399006",
            "index_name": "创业板指", "reason": f"创业板指数行情读取失败：{exc}",
            "rule_version": "chinext_macd_regime_v1",
        }





def get_paper_preflight(market_gate: dict | None = None) -> dict:
    """统一计算模拟引擎运行状态与新开仓准入；数据缺失只关闭开仓，不停止持仓退出监控。"""
    checks: list[dict] = []
    engine_errors: list[str] = []
    watchlist: dict = {"configured": False, "codes": []}
    try:
        from . import paper_watchlist
        watchlist = paper_watchlist.list_watchlist()
        codes = [str(code) for code in (watchlist.get("codes") or [])]
        watchlist_ok = bool(watchlist.get("configured")) and len(codes) == 10 and len(set(codes)) == len(codes)
        checks.append({
            "key": "watchlist_configured", "label": "监控池",
            "passed": watchlist_ok, "blocking_for_entry": True,
            "reason": "监控池包含10只且代码唯一" if watchlist_ok else "自动监控池未配置完整10只有效标的",
            "evidence": {"count": len(codes), "codes": codes},
        })
        latest_snapshot = watchlist.get("latest_snapshot") or {}
        exchange_today = store._exchange_local_datetime().date().isoformat()
        watchlist_fresh = (
            len(codes) == 10
            and int(latest_snapshot.get("selected_count") or 0) == 10
            and str(latest_snapshot.get("as_of") or "")[:10] == exchange_today
        )
        checks.append({
            "key": "watchlist_daily_auto_selection", "label": "当日自动选股快照",
            "passed": watchlist_fresh, "blocking_for_entry": True,
            "reason": "已生成当日10只自动选股快照" if watchlist_fresh
                else "尚未生成当日10只自动选股快照，禁止沿用旧监控池开仓",
            "evidence": {"exchange_date": exchange_today,
                         "snapshot_as_of": latest_snapshot.get("as_of"),
                         "selected_count": latest_snapshot.get("selected_count"),
                         "rule_version": latest_snapshot.get("rule_version")},
        })
    except Exception as exc:
        codes = []
        checks.append({
            "key": "watchlist_configured", "label": "监控池",
            "passed": False, "blocking_for_entry": True,
            "reason": f"监控池读取失败：{str(exc)[:200]}", "evidence": {},
        })

    try:
        spot = bonds.fetch_bond_spot()
        if spot is not None and not spot.empty and "code" in spot.columns:
            available = set(spot["code"].astype(str))
            missing = [code for code in codes if code not in available]
        else:
            missing = codes[:]
        pool_ok = bool(codes) and not missing
        checks.append({
            "key": "watchlist_market_pool", "label": "监控池行情覆盖",
            "passed": pool_ok, "blocking_for_entry": True,
            "reason": "监控池全部存在于当前有效行情池" if pool_ok else "行情池缺失或监控池标的无有效行情",
            "evidence": {"missing_codes": missing},
        })
    except Exception as exc:
        checks.append({
            "key": "watchlist_market_pool", "label": "监控池行情覆盖",
            "passed": False, "blocking_for_entry": True,
            "reason": f"行情池读取失败：{str(exc)[:200]}", "evidence": {},
        })

    try:
        from . import paper_methods
        methods = paper_methods.list_methods().get("methods", [])
        enabled = [item for item in methods if item.get("enabled") and item.get("config_ready")]
        approval_rows = store.connect().execute(
            """SELECT a.strategy_id,a.strategy_version,a.regime,a.variant_key
               FROM fusion_live_approval a
               JOIN fusion_paper_method_config m
                 ON m.strategy_id=a.strategy_id AND m.strategy_version=a.strategy_version
               WHERE a.approved=1 AND m.enabled=1"""
        ).fetchall()
        approved_keys = {(str(row[0]), int(row[1])) for row in approval_rows}
        eligible = [item for item in enabled
                    if (str(item.get("strategy_id")), int(item.get("strategy_version") or 0)) in approved_keys]
        strategy_ok = bool(eligible)
        checks.append({
            "key": "approved_enabled_strategy", "label": "已批准且启用的操盘手法",
            "passed": strategy_ok, "blocking_for_entry": True,
            "reason": f"{len(eligible)}个策略版本已批准并启用" if strategy_ok else "没有同时满足批准、启用和风险配置要求的策略版本",
            "evidence": {"eligible_strategy_versions": [
                {"strategy_id": item.get("strategy_id"), "strategy_version": item.get("strategy_version")}
                for item in eligible
            ]},
        })
    except Exception as exc:
        engine_errors.append(f"策略审批/配置数据库读取失败：{str(exc)[:200]}")
        checks.append({
            "key": "approved_enabled_strategy", "label": "已批准且启用的操盘手法",
            "passed": False, "blocking_for_entry": True,
            "reason": engine_errors[-1], "evidence": {},
        })

    if market_gate is None:
        try:
            market_gate = growth_index_market_gate()
        except Exception as exc:
            market_gate = {"available": False, "buy_environment": False,
                           "risk_off": False, "reason": f"市场行情检查失败：{str(exc)[:200]}"}
    market_ok = bool(market_gate.get("available") and market_gate.get("buy_environment"))
    checks.append({
        "key": "growth_index_entry_gate", "label": "创业板15分钟开仓环境",
        "passed": market_ok, "blocking_for_entry": True,
        "reason": market_gate.get("reason") or (
            "创业板指数红区且量能确认" if market_ok else
            "市场风险关闭或行情未确认，暂停新开仓"
        ),
        "evidence": market_gate,
    })
    entry_allowed = bool(checks) and all(
        item["passed"] for item in checks if item.get("blocking_for_entry")
    )
    return {
        "engine_can_run": not bool(engine_errors),
        "entry_allowed": entry_allowed,
        "mode": "automatic_entry" if entry_allowed else "position_monitor_only",
        "checks": checks,
        "blocking_reasons": [item["reason"] for item in checks
                             if item.get("blocking_for_entry") and not item["passed"]],
        "engine_errors": engine_errors,
        "market_gate": market_gate or {},
        "checked_at": store._exchange_local_datetime().isoformat(),
        "paper_only": True,
    }


def scan_approved_signals_once(now: datetime | None = None) -> dict:
    """扫描已完成分钟Bar；按上一已完成交易日市场状态与审批版本生成幂等委托。"""
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo('Asia/Shanghai'))
    now_utc = now.astimezone(timezone.utc)
    now_local_naive = now.astimezone(ZoneInfo('Asia/Shanghai')).replace(tzinfo=None)
    # 监控池由选股策略自动维护：每个交易日生成一份完整快照，不再要求用户手工选债。
    from . import paper_watchlist
    auto_watchlist = paper_watchlist.ensure_daily_auto_watchlist()
    # 创业板指数作为市场级总控：只有15m MACD红区且放量时才允许策略新开仓。
    # 卖出监控/已有持仓风控在独立循环中继续运行，不受此开仓闸门阻断。
    market_gate = growth_index_market_gate(include_bars=True)
    market_5m = market_gate.pop("_bars_5m", None)
    market_15m = market_gate.pop("_bars_15m", None)
    preflight = get_paper_preflight(market_gate)
    if not preflight.get("entry_allowed"):
        return {
            "scanned": 0, "signals": 0, "orders_created": 0,
            "orders_reused": 0, "skipped": 0,
            "market_regime": (
                "growth_index_risk_off" if market_gate.get("risk_off") else
                "growth_index_unconfirmed" if not market_gate.get("available") else
                "entry_preflight_blocked"
            ),
            "market_gate": market_gate, "preflight": preflight, "auto_watchlist": auto_watchlist,
            "reason": "；".join(preflight.get("blocking_reasons") or ["后端开仓准入未通过"]),
        }
    fusion_live.ensure_schema()
    conn = store.connect()
    fusion_live.expire_pending_paper_orders(now_utc)

    from . import paper_methods
    paper_methods.ensure_schema()
    approvals = conn.execute(
        """SELECT a.strategy_id,a.strategy_version,a.regime,a.variant_key,a.risk_profile,
                  m.max_position_quantity,m.initial_cash,m.max_single_position_ratio,
                  m.max_total_exposure,m.max_daily_loss_ratio,m.max_trade_risk_ratio
           FROM fusion_live_approval a
           JOIN fusion_paper_method_config m
             ON m.strategy_id=a.strategy_id AND m.strategy_version=a.strategy_version
           WHERE a.approved=1 AND m.enabled=1
           ORDER BY a.strategy_id,a.strategy_version,a.regime"""
    ).fetchall()
    if not approvals:
        return {"scanned": 0, "signals": 0, "orders_created": 0,
                "orders_reused": 0, "skipped": 0,
                "reason": "没有启用的已批准操盘手法；请先配置独立模拟账户并启用策略版本"}

    # 市场状态只能使用上一已完成交易日指数日线；当日未收盘数据不得参与判定。
    index_bars = bonds.fetch_index_daily("000001")
    if index_bars is None or index_bars.empty:
        return {"scanned": 0, "signals": 0, "orders_created": 0,
                "orders_reused": 0, "skipped": len(approvals),
                "reason": "指数日线缺失，fail-closed"}
    daily = index_bars.copy()
    daily["date"] = pd.to_datetime(daily["date"]).dt.normalize()
    daily = daily[daily["date"] < pd.Timestamp(now.date())]
    if len(daily) < 30:
        return {"scanned": 0, "signals": 0, "orders_created": 0,
                "orders_reused": 0, "skipped": len(approvals),
                "reason": "上一完成交易日指数历史不足30根，fail-closed"}
    regime_frame = strategy_fusion.classify_market_regimes(daily)
    current_regime = str(regime_frame.iloc[-1]["regime"])
    if current_regime not in ("bull", "sideways", "bear", "high_risk"):
        return {"scanned": 0, "signals": 0, "orders_created": 0,
                "orders_reused": 0, "skipped": len(approvals),
                "market_regime": current_regime, "reason": "市场状态未知，禁止扫描开仓"}

    spot = bonds.fetch_bond_spot()
    if spot is not None and not spot.empty and "price" not in spot.columns:
        for price_column in ("trade", "current_price", "close"):
            if price_column in spot.columns:
                spot = spot.rename(columns={price_column: "price"})
                break
    if spot is None or spot.empty or not {"code", "amount"}.issubset(spot.columns):
        return {"scanned": 0, "signals": 0, "orders_created": 0,
                "orders_reused": 0, "skipped": len(approvals),
                "market_regime": current_regime, "reason": "转债行情池缺失，fail-closed"}
    # 模拟自动操盘必须先配置固定10只监控债券；不再默认扫描成交额前30只。
    from . import paper_watchlist
    watchlist = paper_watchlist.list_watchlist()
    if not watchlist.get("configured"):
        return {
            "scanned": 0, "signals": 0, "orders_created": 0,
            "orders_reused": 0, "skipped": 0,
            "market_regime": current_regime,
            "reason": "尚未配置恰好10只可转债监控池，自动模拟扫描保持关闭",
            "watchlist": watchlist,
            "growth_index_gate": market_gate,
        }
    codes = watchlist["codes"]
    available_codes = set(spot["code"].astype(str))
    missing_codes = [code for code in codes if code not in available_codes]
    if missing_codes:
        return {
            "scanned": 0, "signals": 0, "orders_created": 0,
            "orders_reused": 0, "skipped": len(missing_codes),
            "market_regime": current_regime,
            "reason": "监控池债券不在当前有效行情池，禁止启动自动模拟",
            "missing_watchlist_codes": missing_codes,
            "growth_index_gate": market_gate,
        }

    stats = {"scanned": 0, "signals": 0, "orders_created": 0,
             "orders_reused": 0, "skipped": 0, "market_regime": current_regime,
             "growth_index_gate": market_gate, "preflight": preflight}
    account_snapshots = {
        item["account_id"]: item for item in paper_methods.list_accounts()["accounts"]
    }
    spot_price_by_code = {}
    if "price" in spot.columns:
        price_rows = spot.copy()
        price_rows["code"] = price_rows["code"].astype(str)
        price_rows["price"] = pd.to_numeric(price_rows["price"], errors="coerce")
        spot_price_by_code = {
            str(row["code"]): float(row["price"])
            for row in price_rows.to_dict("records")
            if pd.notna(row.get("price")) and float(row["price"]) > 0
        }
    for (strategy_id, version, approved_regime, variant_key, risk_profile,
         method_max_quantity, method_initial_cash, max_single_ratio,
         max_total_exposure, max_daily_loss_ratio, max_trade_risk_ratio) in approvals:
        if approved_regime != current_regime:
            continue
        definition = store.get_fusion_strategy(strategy_id, int(version))
        if not definition:
            stats["skipped"] += len(codes)
            continue
        execution = definition.get("execution") or {}
        configured_quantity = execution.get("paper_quantity")
        if configured_quantity is None:
            log.warning("模拟扫描拒绝未显式配置paper_quantity的策略 strategy=%s version=%s",
                        strategy_id, version)
            stats["skipped"] += len(codes)
            continue
        quantity = min(int(configured_quantity), int(method_max_quantity))
        if quantity < 50 or quantity % 10:
            log.warning("分批建仓要求paper_quantity至少50张且为10张整数倍 strategy=%s version=%s",
                        strategy_id, version)
            stats["skipped"] += len(codes)
            continue
        for code in codes:
            stats["scanned"] += 1
            try:
                # 待成交委托期间不重复发单；已有持仓允许按策略阶段追加，但必须复用原持仓。
                pending = conn.execute(
                    """SELECT 1 FROM fusion_paper_order
                       WHERE strategy_id=? AND strategy_version=? AND code=? AND status='pending'
                       LIMIT 1""",
                    (strategy_id, int(version), code),
                ).fetchone()
                if pending:
                    continue
                open_position = conn.execute(
                    """SELECT position_id,quantity,strategy_version FROM fusion_paper_position
                       WHERE strategy_id=? AND strategy_version=? AND code=? AND status='open' LIMIT 1""",
                    (strategy_id, int(version), code),
                ).fetchone()
                if open_position and int(open_position[2]) != int(version):
                    # 不同策略版本不能共用同一持仓，避免版本归属和绩效统计混淆。
                    continue
                position_id = open_position[0] if open_position else None
                current_quantity = int(open_position[1]) if open_position else 0
                current_ratio = min(1.0, current_quantity / quantity)
                bars = bonds.fetch_bond_kline(code, "1")
                if bars is None or len(bars) < 60:
                    stats["skipped"] += 1
                    continue
                # 正股5m联动与行为规则共用同一份映射行情，避免重复请求。
                stock_bars = None
                try:
                    mapping = bonds.bond_stock_mapping(code)
                    stock_code = mapping.get("stock_code")
                    if stock_code:
                        from .bonds import fetch_stock_kline
                        stock_bars = fetch_stock_kline(stock_code, "1")
                except Exception:
                    stock_bars = None
                previous_day = bonds.fetch_bond_kline(code, "15")
                from .paper_strategy_runtime import evaluate_paper_strategy
                behavior_decision = evaluate_paper_strategy(
                    bars, now_local_naive, stock_1m=stock_bars,
                    market_5m=market_5m, market_15m=market_15m,
                    previous_day=previous_day,
                    strategy_config=definition["config"],
                    position_ratio=current_ratio,
                )
                # 决策运行时已统一融合行为规则与策略编译器；不在引擎重复计算信号。
                if (behavior_decision.get("action") != "BUY"
                        or behavior_decision.get("runtime", {}).get("fusion_available") is not True):
                    continue
                from .paper_strategy_runtime import target_position_ratio
                target_ratio = target_position_ratio(behavior_decision, current_ratio)
                # 首次只允许20%试探仓；后续由统一阶段映射提升至50%/100%。
                if current_quantity == 0:
                    target_ratio = min(target_ratio, 0.20)
                target_quantity = int(quantity * target_ratio // 10) * 10
                signal_bar_at = behavior_decision.get("runtime", {}).get("signal_bar_at")
                if not signal_bar_at:
                    stats["skipped"] += 1
                    continue
                signal_at = pd.Timestamp(signal_bar_at).to_pydatetime()
                if signal_at.tzinfo is None:
                    signal_at = signal_at.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                signal_at = signal_at.astimezone(timezone.utc)
                account_id = f"{strategy_id}@{int(version)}"
                account_snapshot = account_snapshots.get(account_id)
                stop_loss_pct = execution.get("stop_loss_pct")
                if stop_loss_pct is None:
                    stop_loss_pct = (definition.get("risk") or {}).get("stop_loss_pct")
                current_price = spot_price_by_code.get(str(code))
                risk_result = paper_methods.evaluate_entry_capacity(
                    strategy_id, int(version), str(code), float(current_price or 0),
                    current_quantity, target_quantity, account_snapshot,
                    stop_loss_pct=stop_loss_pct,
                    max_single_position_ratio=float(max_single_ratio),
                    max_total_exposure=float(max_total_exposure),
                    max_daily_loss_ratio=float(max_daily_loss_ratio),
                    max_trade_risk_ratio=float(max_trade_risk_ratio),
                )
                if not risk_result["allowed"]:
                    stats["skipped"] += 1
                    risk_event_id = hashlib.sha256(
                        f"{strategy_id}:{version}:{code}:{signal_bar_at}:risk_reject".encode()
                    ).hexdigest()
                    fusion_live.record_paper_event({
                        "event_id": risk_event_id, "event_type": "risk_reject",
                        "code": str(code), "strategy_id": strategy_id,
                        "strategy_version": int(version), "occurred_at": signal_at.isoformat(),
                        "market_regime": current_regime,
                        "price": current_price, "reason": risk_result["reason"],
                        "decision": {"account_id": account_id, "risk": risk_result,
                                     "risk_config": {"stop_loss_pct": stop_loss_pct,
                                         "max_single_position_ratio": max_single_ratio,
                                         "max_total_exposure": max_total_exposure,
                                         "max_daily_loss_ratio": max_daily_loss_ratio,
                                         "max_trade_risk_ratio": max_trade_risk_ratio},
                                     "behavior": behavior_decision},
                    })
                    continue
                target_quantity = int(risk_result["target_quantity"])
                order_quantity = max(0, target_quantity - current_quantity)
                if order_quantity < 10:
                    continue
                stats["signals"] += 1
                # 全链路时间统一存UTC，避免本地时区字符串比较造成委托错误过期。
                approval = fusion_live.select_approved_variant(
                    strategy_id, int(version), current_regime)
                if not approval or approval["variant_key"] != variant_key:
                    stats["skipped"] += 1
                    continue
                expires_at = signal_at + timedelta(minutes=3)
                result = fusion_live.enqueue_paper_order(
                    strategy_id, int(version), code, current_regime, variant_key,
                    signal_at.isoformat(), expires_at.isoformat(), order_quantity,
                    position_id=position_id)
                if result.get("idempotent_reuse"):
                    stats["orders_reused"] += 1
                else:
                    stats["orders_created"] += 1
                    fusion_live.record_paper_event({
                        "event_type": "signal", "code": code,
                        "strategy_id": strategy_id, "strategy_version": int(version),
                        "occurred_at": signal_at.isoformat(),
                        "market_regime": current_regime,
                        "signal_score": float(behavior_decision.get("runtime", {}).get("fusion_score") or 0.0),
                        "price": float(behavior_decision.get("runtime", {}).get("signal_price") or 0.0),
                        "quantity": order_quantity,
                        "reason": behavior_decision.get("reason") or "策略审批与盘中行为规则共同确认",
                        "decision": {"variant_key": variant_key, "risk_profile": risk_profile,
                                     "account_id": account_id,
                                     "risk": risk_result,
                                     "risk_config": {"stop_loss_pct": stop_loss_pct,
                                         "max_single_position_ratio": max_single_ratio,
                                         "max_total_exposure": max_total_exposure,
                                         "max_daily_loss_ratio": max_daily_loss_ratio,
                                         "max_trade_risk_ratio": max_trade_risk_ratio},
                                     "order_id": result["order_id"],
                                     "behavior": behavior_decision,
                                     "entry_score": float(behavior_decision.get("runtime", {}).get("fusion_score") or 0.0)},
                    })
            except Exception as exc:
                stats["skipped"] += 1
                log.warning("模拟策略扫描跳过 strategy=%s version=%s code=%s: %s",
                            strategy_id, version, code, exc)
    return stats


def _paper_timestamp_utc(value) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(ZoneInfo('Asia/Shanghai'))
    return stamp.tz_convert("UTC").to_pydatetime()


def match_pending_paper_orders_once(now: datetime | None = None,
                                    max_participation: float = 0.05) -> dict:
    """用信号之后的首根已完成可执行分钟Bar撮合；状态或口径不明时只记no_fill。"""
    from .config import BOND_COST
    from .paper_execution import (calculate_bar_fill, validate_bond_price_band,
                                  validate_next_completed_bar)

    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo('Asia/Shanghai'))
    now_utc = now.astimezone(timezone.utc)
    fusion_live.ensure_schema()
    conn = store.connect()
    fusion_live.expire_pending_paper_orders(now_utc)
    orders = conn.execute(
        """SELECT order_id,strategy_id,strategy_version,code,market_regime,variant_key,
                  signal_at,expires_at,requested_quantity,filled_quantity,side,position_id
           FROM fusion_paper_order WHERE status='pending' ORDER BY signal_at LIMIT 200"""
    ).fetchall()
    stats = {"orders_checked": 0, "fills": 0, "no_fills": 0, "expired": 0,
             "skipped": 0}
    for order in orders:
        (order_id, strategy_id, version, code, regime, variant_key, signal_at,
         expires_at, requested, filled, side, position_id) = order
        stats["orders_checked"] += 1
        try:
            signal_ts = _paper_timestamp_utc(signal_at)
            expiry_ts = _paper_timestamp_utc(expires_at)
            if now_utc > expiry_ts:
                stats["expired"] += 1
                continue
            bars = bonds.fetch_bond_kline(code, "1")
            if bars is None or bars.empty or "datetime" not in bars:
                stats["skipped"] += 1
                continue
            work = bars.sort_values("datetime").reset_index(drop=True)
            fill_row = conn.execute(
                "SELECT MAX(bar_at) FROM fusion_paper_fill WHERE order_id=?",
                (order_id,),
            ).fetchone()[0]
            last_fill_ts = _paper_timestamp_utc(fill_row) if fill_row else signal_ts
            no_fill_rows = conn.execute(
                "SELECT bar_at FROM fusion_paper_no_fill WHERE order_id=?",
                (order_id,),
            ).fetchall()
            seen_no_fill = {_paper_timestamp_utc(row[0]) for row in no_fill_rows}
            candidate = None
            for _, row in work.iterrows():
                bar_ts = _paper_timestamp_utc(row["datetime"])
                if bar_ts <= last_fill_ts or bar_ts in seen_no_fill:
                    continue
                if bar_ts <= signal_ts or bar_ts + timedelta(minutes=1) > now_utc:
                    continue
                candidate = (bar_ts, row)
                break
            if candidate is None:
                continue
            bar_ts, bar = candidate
            bar_check = validate_next_completed_bar(
                bar_ts, signal_ts, now_utc, period_minutes=1)
            if not bar_check["eligible"]:
                fusion_live.record_paper_no_fill(
                    order_id, bar_ts.isoformat(), bar_check["reason"])
                stats["no_fills"] += 1
                continue
            metadata = {
                "volume_source": bar.get("volume_source"),
                "volume_unit": bar.get("volume_unit"),
                "volume_mode": bar.get("volume_mode"),
                "volume_period": bar.get("volume_period"),
            }

            # 缺少上市日期/前收盘价时不能判断首日特殊规则和常规20%价格边界。
            profile = conn.execute(
                "SELECT listing_date,status FROM bond_profile WHERE code=?", (code,)
            ).fetchone()
            if not profile or not profile[0] or profile[1] != "active":
                fusion_live.record_paper_no_fill(
                    order_id, bar_ts.isoformat(), "转债上市日期或在市状态缺失")
                stats["no_fills"] += 1
                continue
            daily = bonds.fetch_bond_daily(code)
            if daily is None or daily.empty or not {"date", "close"}.issubset(daily.columns):
                fusion_live.record_paper_no_fill(
                    order_id, bar_ts.isoformat(), "缺少前收盘价，无法校验涨跌幅边界")
                stats["no_fills"] += 1
                continue
            daily_work = daily.copy()
            daily_work["date"] = pd.to_datetime(daily_work["date"]).dt.date
            bar_day = pd.Timestamp(bar_check["exchange_time"]).date()
            previous = daily_work[daily_work["date"] < bar_day].sort_values("date")
            if previous.empty:
                fusion_live.record_paper_no_fill(
                    order_id, bar_ts.isoformat(), "缺少上一交易日收盘价")
                stats["no_fills"] += 1
                continue
            previous_close = float(previous.iloc[-1]["close"])
            price_check = validate_bond_price_band(
                bar, bar_ts, previous_close, profile[0], profile[1])
            if not price_check["eligible"]:
                fusion_live.record_paper_no_fill(
                    order_id, bar_ts.isoformat(), price_check["reason"])
                stats["no_fills"] += 1
                continue

            remaining = int(requested) - int(filled)
            fill_calc = calculate_bar_fill(
                bar, remaining, side=side, max_participation=max_participation,
                commission=float(BOND_COST.commission),
                min_commission=float(BOND_COST.min_commission),
                slippage=float(BOND_COST.slippage), lot_size=10,
                expected_period="1",
            )
            if not fill_calc["eligible"]:
                fusion_live.record_paper_no_fill(
                    order_id, bar_ts.isoformat(), fill_calc["reason"])
                stats["no_fills"] += 1
                continue
            volume = fill_calc["bar_volume"]
            expected_fill_quantity = fill_calc["quantity"]
            open_price = fill_calc["reference_price"]
            fee = fill_calc["fee"]
            try:
                if side == "SELL":
                    result = fusion_live.apply_paper_exit_fill(
                        order_id, bar_ts.isoformat(), open_price, remaining,
                        fee=fee, slippage=float(BOND_COST.slippage),
                        volume_metadata=metadata, bar_volume=volume,
                        max_participation=max_participation, bar_period="1",
                    )
                else:
                    result = fusion_live.apply_paper_fill(
                        order_id, bar_ts.isoformat(), open_price, remaining,
                        fee=fee, slippage=float(BOND_COST.slippage),
                        volume_metadata=metadata, bar_volume=volume,
                        max_participation=max_participation, bar_period="1",
                    )
                stats["fills"] += 1
            except ValueError as exc:
                fusion_live.record_paper_no_fill(
                    order_id, bar_ts.isoformat(), str(exc))
                stats["no_fills"] += 1
        except Exception as exc:
            stats["skipped"] += 1
            log.warning("模拟委托撮合跳过 order=%s code=%s: %s", order_id, code, exc)
    return stats


def monitor_paper_exits_once(now: datetime | None = None) -> dict:
    """根据已完成分钟Bar监控止损、止盈、策略退出和尾盘强制退出信号。"""
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    now_utc = now.astimezone(timezone.utc)
    now_local_naive = now.replace(tzinfo=None)
    fusion_live.ensure_schema()
    conn = store.connect()
    positions = conn.execute(
        """SELECT position_id,strategy_id,strategy_version,code,market_regime,
                  variant_key,entry_price,quantity,entry_at
           FROM fusion_paper_position WHERE status='open' ORDER BY entry_at"""
    ).fetchall()
    stats = {"positions_checked":0,"exit_signals":0,"orders_created":0,
             "orders_reused":0,"risk_warnings":0,"skipped":0}
    for pos in positions:
        (position_id,strategy_id,version,code,regime,variant_key,
         entry_price,quantity,entry_at) = pos
        # position.quantity 在部分卖出时已经更新为剩余持仓。
        quantity = max(0, int(quantity))
        stats["positions_checked"] += 1
        if quantity < 10:
            stats["skipped"] += 1
            continue
        try:
            definition = store.get_fusion_strategy(strategy_id,int(version))
            if not definition:
                stats["skipped"] += 1
                continue
            config = definition.get("config") or definition.get("strategy_config") or {}
            execution = definition.get("execution") or {}
            risk = definition.get("risk") or {}
            stop_loss = execution.get("stop_loss_pct",risk.get("stop_loss_pct"))
            take_profit = execution.get("take_profit_pct",risk.get("take_profit_pct"))
            bars = bonds.fetch_bond_kline(code,"1")
            if bars is None or bars.empty or "datetime" not in bars:
                stats["skipped"] += 1
                continue
            work = bars.sort_values("datetime").reset_index(drop=True)
            work["_bar_utc"] = work["datetime"].map(_paper_timestamp_utc)
            completed = work[work["_bar_utc"].map(
                lambda stamp: stamp + timedelta(minutes=1) <= now_utc)]
            if completed.empty:
                stats["skipped"] += 1
                continue
            latest = completed.iloc[-1]
            bar_at = latest["_bar_utc"]
            close_price = float(latest["close"])
            if close_price <= 0 or not pd.notna(close_price):
                stats["skipped"] += 1
                continue
            entry_price = float(entry_price)
            pnl_ratio = close_price / entry_price - 1
            reason = None

            behavior_decision = None
            try:
                from .paper_strategy_runtime import evaluate_paper_strategy
                stock_1m = None
                try:
                    mapping = bonds.bond_stock_mapping(code)
                    stock_code = mapping.get("stock_code")
                    if stock_code:
                        from .bonds import fetch_stock_kline
                        stock_1m = fetch_stock_kline(stock_code, "1")
                except Exception:
                    stock_1m = None
                previous_day = bonds.fetch_bond_kline(code, "15")
                behavior_decision = evaluate_paper_strategy(
                    completed.drop(columns=["_bar_utc"]), now_local_naive,
                    stock_1m=stock_1m, previous_day=previous_day,
                    strategy_config=config if config else None,
                    position_ratio=1.0,
                )
                if behavior_decision.get("action") == "SELL":
                    reason = behavior_decision.get("reason") or "盘中行为规则触发卖出"
            except Exception as rule_exc:
                log.warning("盘中行为卖出规则评估失败 position=%s: %s",
                            position_id, rule_exc)
            warning_type = None
            warning_reason = None
            if stop_loss is not None:
                sl = float(stop_loss)
                if 1 < sl <= 50:
                    sl /= 100.0
                if not 0 < sl <= 0.5:
                    raise ValueError("stop_loss_pct必须在0到0.5之间")
                if pnl_ratio <= -sl:
                    reason = "止损触发"
                elif pnl_ratio <= -sl * 0.75:
                    warning_type = "near_stop"
                    warning_reason = f"持仓浮亏{pnl_ratio*100:.2f}%，已达到止损阈值的75%，请关注退出执行"
            if reason is None and take_profit is not None:
                tp = float(take_profit)
                if 1 < tp <= 100:
                    tp /= 100.0
                if not 0 < tp <= 1:
                    raise ValueError("take_profit_pct必须在0到1之间")
                if pnl_ratio >= tp:
                    reason = "止盈触发"
                elif warning_type is None and pnl_ratio >= tp * 0.75:
                    warning_type = "near_take_profit"
                    warning_reason = f"持仓浮盈{pnl_ratio*100:.2f}%，已达到止盈阈值的75%"
            if warning_type and warning_reason:
                warning_id = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"paper-risk-warning:{position_id}:{warning_type}:{bar_at.date().isoformat()}",
                ).hex
                warning = fusion_live.record_paper_event({
                    "event_id": warning_id, "event_type": "risk_warning",
                    "code": code, "strategy_id": strategy_id,
                    "strategy_version": int(version), "occurred_at": bar_at.isoformat(),
                    "market_regime": regime, "price": close_price,
                    "quantity": int(quantity), "reason": warning_reason,
                    "decision": {"position_id": position_id, "warning_type": warning_type,
                                 "pnl_ratio": pnl_ratio, "stop_loss_pct": stop_loss,
                                 "take_profit_pct": take_profit},
                })
                if warning.get("persisted"):
                    stats["risk_warnings"] += 1
            local_time = bar_at.to_pydatetime().astimezone()
            if reason is None and local_time.hour == 14 and local_time.minute >= 57:
                reason = "日内尾盘强制退出"
            if reason is None:
                continue
            # 若同一持仓已有未结束卖出委托，不重复创建；保留原委托完成部分成交。
            pending = conn.execute(
                """SELECT 1 FROM fusion_paper_order WHERE position_id=? AND side='SELL'
                   AND status='pending' LIMIT 1""",(position_id,)
            ).fetchone()
            if pending:
                continue
            stats["exit_signals"] += 1
            expiry = bar_at + timedelta(minutes=3)
            if expiry <= now_utc:
                expiry = now_utc + timedelta(minutes=3)
            result = fusion_live.enqueue_paper_exit_order(
                position_id,bar_at.isoformat(),expiry.isoformat(),int(quantity),reason)
            stats["orders_created" if not result.get("idempotent_reuse") else "orders_reused"] += 1
            if not result.get("idempotent_reuse"):
                fusion_live.record_paper_event({
                    "event_type": "signal", "code": code,
                    "strategy_id": strategy_id, "strategy_version": int(version),
                    "occurred_at": bar_at.isoformat(), "market_regime": regime,
                    "price": close_price, "quantity": int(quantity),
                    "reason": reason or "持仓退出信号",
                    "decision": behavior_decision or {"source": "risk_engine", "action": "SELL"},
                    "position_id": position_id,
                })
        except Exception as exc:
            stats["skipped"] += 1
            log.warning("模拟持仓退出监控跳过 position=%s: %s",position_id,exc)
    return stats


def evaluate_paper_degradation_once(min_samples: int = 20, window: int = 50,
                                        win_rate_tolerance: float = 0.10,
                                        avg_return_tolerance: float = 0.005) -> dict:
    """按策略/版本/状态/variant/转债滚动比较纸面实绩与审批时保存的OOS基准，只告警不切换。"""
    min_samples, window = int(min_samples), int(window)
    if min_samples < 5 or window < min_samples or window > 500:
        raise ValueError("退化监控要求5<=min_samples<=window<=500")
    if not 0 <= win_rate_tolerance <= 1 or not 0 <= avg_return_tolerance <= 1:
        raise ValueError("退化容忍带必须在0到1之间")
    fusion_live.ensure_schema()
    conn = store.connect()
    rows = conn.execute(
        """SELECT strategy_id,strategy_version,code,market_regime,variant_key,
                  entry_price,exit_quantity,realized_pnl,exit_at
           FROM fusion_paper_position
           WHERE status='closed' AND exit_quantity>0 AND entry_price>0
           ORDER BY exit_at DESC"""
    ).fetchall()
    groups = {}
    for row in rows:
        key = (row[0],int(row[1]),row[3],row[4],row[2])
        groups.setdefault(key,[]).append(row)
    created = []
    skipped = 0
    evaluated_at = datetime.now(timezone.utc).isoformat()
    z = 1.96
    for (strategy_id,version,regime,variant_key,code), trades in groups.items():
        sample = trades[:window]
        n = len(sample)
        if n < min_samples:
            skipped += 1
            continue
        approval = conn.execute(
            """SELECT evidence_json FROM fusion_live_approval
               WHERE strategy_id=? AND strategy_version=? AND regime=? AND variant_key=?""",
            (strategy_id,version,regime,variant_key),
        ).fetchone()
        if not approval:
            skipped += 1
            continue
        try:
            evidence = json.loads(approval[0] or "{}")
        except (TypeError,ValueError):
            skipped += 1
            continue
        baseline = evidence.get("oos_baseline") or evidence
        returns = [
            float(row[7]) / (float(row[5]) * int(row[6]))
            for row in sample if int(row[6]) > 0 and float(row[5]) > 0
        ]
        if len(returns) < min_samples:
            skipped += 1
            continue
        wins = sum(value > 0 for value in returns)
        win_rate = wins / len(returns)
        n = len(returns)
        denom = 1 + z*z/n
        center = (win_rate + z*z/(2*n)) / denom
        margin = z * math.sqrt(win_rate*(1-win_rate)/n + z*z/(4*n*n)) / denom
        win_lower, win_upper = center-margin, center+margin
        mean_return = sum(returns)/n
        variance = sum((value-mean_return)**2 for value in returns)/(n-1)
        return_margin = z * math.sqrt(variance/n)
        return_lower, return_upper = mean_return-return_margin, mean_return+return_margin
        window_start = str(sample[-1][8])
        window_end = str(sample[0][8])
        metrics = []
        baseline_win = baseline.get("oos_win_rate",baseline.get("win_rate"))
        if baseline_win is not None:
            baseline_win = float(baseline_win)
            if not 0 <= baseline_win <= 1:
                raise ValueError("审批证据中的OOS胜率必须是0到1之间的小数")
            if win_rate < baseline_win-win_rate_tolerance and win_upper < baseline_win:
                metrics.append(("win_rate",win_rate,baseline_win,win_lower,win_upper,
                                "滚动胜率低于OOS基准且95% Wilson上界仍未达到基准"))
        baseline_return = baseline.get("oos_avg_return_pct",
                                       baseline.get("avg_return_pct"))
        if baseline_return is not None:
            baseline_return = float(baseline_return)
            if mean_return < baseline_return-avg_return_tolerance and return_upper < baseline_return:
                metrics.append(("avg_return_pct",mean_return,baseline_return,
                                return_lower,return_upper,
                                "滚动费用后平均收益低于OOS基准且95%置信上界仍未达到基准"))
        for metric,observed,base,lower,upper,reason in metrics:
            alert_id = uuid.uuid4().hex
            cur = conn.execute(
                """INSERT OR IGNORE INTO fusion_paper_degradation_alert
                   (alert_id,strategy_id,strategy_version,market_regime,variant_key,code,
                    window_start,window_end,sample_count,metric,observed_value,baseline_value,
                    confidence_lower,confidence_upper,reason,evaluated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (alert_id,strategy_id,version,regime,variant_key,code,window_start,
                 window_end,n,metric,observed,base,lower,upper,reason,evaluated_at),
            )
            if cur.rowcount:
                created.append({"alert_id":alert_id,"strategy_id":strategy_id,
                    "version":version,"regime":regime,"variant_key":variant_key,
                    "code":code,"sample_count":n,"metric":metric,
                    "observed":observed,"baseline":base,
                    "confidence_interval":[lower,upper],"reason":reason})
    conn.commit()
    return {"evaluated_groups":len(groups),"alerts_created":created,
            "alerts_count":len(created),"skipped":skipped,
            "policy":"只告警，不自动切换策略或修改审批状态"}


def list_paper_degradation_alerts(strategy_id: str | None = None,
                                  limit: int = 100) -> dict:
    fusion_live.ensure_schema()
    limit = max(1,min(int(limit),500))
    sql = """SELECT alert_id,strategy_id,strategy_version,market_regime,variant_key,
                    code,window_start,window_end,sample_count,metric,observed_value,
                    baseline_value,confidence_lower,confidence_upper,reason,evaluated_at
             FROM fusion_paper_degradation_alert"""
    args = []
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args.append(strategy_id)
    sql += " ORDER BY evaluated_at DESC LIMIT ?"
    args.append(limit)
    rows = store.connect().execute(sql,args).fetchall()
    fields = ("alert_id","strategy_id","strategy_version","market_regime","variant_key",
              "code","window_start","window_end","sample_count","metric","observed_value",
              "baseline_value","confidence_lower","confidence_upper","reason","evaluated_at")
    return {"alerts":[dict(zip(fields,row)) for row in rows]}


class FusionPaperEngine:
    """可停止、可重启、单实例的模拟信号扫描服务。"""

    def __init__(self, scan_fn: Callable[[], dict] = scan_approved_signals_once,
                 interval_seconds: int = 15):
        self._scan_fn = scan_fn
        self.interval_seconds = max(5, int(interval_seconds))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_scan_at: str | None = None
        self.last_result: dict | None = None
        self.last_error: str | None = None
        self.last_market_gate: dict | None = None
        self.last_equity_snapshot_at: datetime | None = None

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event = threading.Event()
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="fusion-paper-engine")
            self._thread.start()
            return True

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                current_exchange = store._exchange_local_datetime()
                if (store.is_trading_day(current_exchange.date())
                        and (current_exchange.hour, current_exchange.minute) >= (15, 5)):
                    from . import paper_reports
                    paper_reports.generate_daily_report_if_missing(current_exchange.date())
                if store.is_trading_time():
                    scan_result = self._scan_fn()
                    self.last_market_gate = (scan_result.get("growth_index_gate") or scan_result.get("market_gate") or growth_index_market_gate())
                    exit_result = monitor_paper_exits_once()
                    match_result = match_pending_paper_orders_once()
                    # 手动模拟账户与策略模拟账户隔离，但共享本地Bar撮合周期和成交量闸门。
                    from . import manual_paper
                    manual_match_result = manual_paper.match_pending(period="15")
                    degradation_result = evaluate_paper_degradation_once()
                    equity_snapshot_result = None
                    if (self.last_equity_snapshot_at is None
                            or (current_exchange - self.last_equity_snapshot_at).total_seconds() >= 60):
                        from . import paper_reports
                        equity_snapshot_result = paper_reports.record_equity_snapshots()
                        self.last_equity_snapshot_at = current_exchange
                    self.last_result = {"scan": scan_result, "exits": exit_result,
                                        "match": match_result,
                                        "manual_match": manual_match_result,
                                        "degradation": degradation_result,
                                        "equity_snapshot": equity_snapshot_result}
                    self.last_scan_at = datetime.now().isoformat(timespec="seconds")
                    self.last_error = None
            except Exception as exc:
                self.last_error = str(exc)[:300]
                log.exception("融合策略模拟扫描服务异常")
            self._stop_event.wait(self.interval_seconds)

    def stop(self, timeout: float = 10.0) -> bool:
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, float(timeout)))
        stopped = not thread.is_alive()
        if stopped:
            with self._lock:
                self._thread = None
        return stopped

    def status(self) -> dict:
        thread = self._thread
        return {"running": bool(thread and thread.is_alive()),
                "last_scan_at": self.last_scan_at,
                "last_result": self.last_result,
                "last_error": self.last_error,
                "growth_index_gate": self.last_market_gate,
                "interval_seconds": self.interval_seconds}


paper_engine = FusionPaperEngine()
