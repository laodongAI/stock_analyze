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
    """Application-owned approved-signal scan; retained as a compatibility entry point."""
    from app.dependencies import get_fusion_paper_worker_service
    return get_fusion_paper_worker_service().scan_approved_signals_once(now)

def _paper_timestamp_utc(value) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(ZoneInfo('Asia/Shanghai'))
    return stamp.tz_convert("UTC").to_pydatetime()


def match_pending_paper_orders_once(now: datetime | None = None,
                                    max_participation: float = 0.05) -> dict:
    """Application-owned next-completed-bar matching; compatibility entry point."""
    from app.dependencies import get_fusion_paper_worker_service
    return get_fusion_paper_worker_service().match_pending_paper_orders_once(
        now, max_participation)

def monitor_paper_exits_once(now: datetime | None = None) -> dict:
    """Application-owned position exit monitoring; compatibility entry point."""
    from app.dependencies import get_fusion_paper_worker_service
    return get_fusion_paper_worker_service().monitor_paper_exits_once(now)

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
