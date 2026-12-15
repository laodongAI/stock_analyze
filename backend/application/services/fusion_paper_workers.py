"""Application use cases for fusion-paper worker decisions and orchestration."""
from __future__ import annotations

import hashlib
import math
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd


def _paper_timestamp_utc(value) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(ZoneInfo('Asia/Shanghai'))
    return stamp.tz_convert("UTC").to_pydatetime()

class FusionPaperWorkerService:
    """Own scan, next-completed-bar matching and exit orchestration."""

    def scan_approved_signals_once(self, now: datetime | None = None) -> dict:
        """扫描已完成分钟Bar；按上一已完成交易日市场状态与审批版本生成幂等委托。"""
            bonds = self._gateway.bonds
            fusion_live = self._gateway.fusion_live
            store = self._gateway.store
            strategy_fusion = self._gateway.strategy_fusion
            paper_watchlist = self._gateway.paper_watchlist
            paper_methods = self._gateway.paper_methods
            log = self._gateway.logger
            growth_index_market_gate = self._gateway.growth_index_market_gate
            get_paper_preflight = self._gateway.get_paper_preflight
            evaluate_paper_strategy = self._gateway.evaluate_paper_strategy
            target_position_ratio = self._gateway.target_position_ratio
            fetch_stock_kline = self._gateway.fetch_stock_kline
            BOND_COST = self._gateway.BOND_COST
            calculate_bar_fill = self._gateway.calculate_bar_fill
            validate_bond_price_band = self._gateway.validate_bond_price_band
            validate_next_completed_bar = self._gateway.validate_next_completed_bar
        now = now or datetime.now().astimezone()
        if now.tzinfo is None:
            now = now.replace(tzinfo=ZoneInfo('Asia/Shanghai'))
        now_utc = now.astimezone(timezone.utc)
        now_local_naive = now.astimezone(ZoneInfo('Asia/Shanghai')).replace(tzinfo=None)
        # 监控池由选股策略自动维护：每个交易日生成一份完整快照，不再要求用户手工选债。
            # paper_watchlist is supplied by the infrastructure gateway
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
    
            # paper_methods is supplied by the infrastructure gateway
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
            # paper_watchlist is supplied by the infrastructure gateway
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
                            # fetch_stock_kline is supplied by the infrastructure gateway
                            stock_bars = fetch_stock_kline(stock_code, "1")
                    except Exception:
                        stock_bars = None
                    previous_day = bonds.fetch_bond_kline(code, "15")
                    # evaluate_paper_strategy is supplied by the infrastructure gateway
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
                    # target_position_ratio is supplied by the infrastructure gateway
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

    def match_pending_paper_orders_once(self, now: datetime | None = None,
                                        max_participation: float = 0.05) -> dict:
        """用信号之后的首根已完成可执行分钟Bar撮合；状态或口径不明时只记no_fill。"""
            bonds = self._gateway.bonds
            fusion_live = self._gateway.fusion_live
            store = self._gateway.store
            strategy_fusion = self._gateway.strategy_fusion
            paper_watchlist = self._gateway.paper_watchlist
            paper_methods = self._gateway.paper_methods
            log = self._gateway.logger
            growth_index_market_gate = self._gateway.growth_index_market_gate
            get_paper_preflight = self._gateway.get_paper_preflight
            evaluate_paper_strategy = self._gateway.evaluate_paper_strategy
            target_position_ratio = self._gateway.target_position_ratio
            fetch_stock_kline = self._gateway.fetch_stock_kline
            BOND_COST = self._gateway.BOND_COST
            calculate_bar_fill = self._gateway.calculate_bar_fill
            validate_bond_price_band = self._gateway.validate_bond_price_band
            validate_next_completed_bar = self._gateway.validate_next_completed_bar
    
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

    def monitor_paper_exits_once(self, now: datetime | None = None) -> dict:
        """根据已完成分钟Bar监控止损、止盈、策略退出和尾盘强制退出信号。"""
            bonds = self._gateway.bonds
            fusion_live = self._gateway.fusion_live
            store = self._gateway.store
            strategy_fusion = self._gateway.strategy_fusion
            paper_watchlist = self._gateway.paper_watchlist
            paper_methods = self._gateway.paper_methods
            log = self._gateway.logger
            growth_index_market_gate = self._gateway.growth_index_market_gate
            get_paper_preflight = self._gateway.get_paper_preflight
            evaluate_paper_strategy = self._gateway.evaluate_paper_strategy
            target_position_ratio = self._gateway.target_position_ratio
            fetch_stock_kline = self._gateway.fetch_stock_kline
            BOND_COST = self._gateway.BOND_COST
            calculate_bar_fill = self._gateway.calculate_bar_fill
            validate_bond_price_band = self._gateway.validate_bond_price_band
            validate_next_completed_bar = self._gateway.validate_next_completed_bar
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
                    # evaluate_paper_strategy is supplied by the infrastructure gateway
                    stock_1m = None
                    try:
                        mapping = bonds.bond_stock_mapping(code)
                        stock_code = mapping.get("stock_code")
                        if stock_code:
                            # fetch_stock_kline is supplied by the infrastructure gateway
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

__all__ = ["FusionPaperWorkerService"]
