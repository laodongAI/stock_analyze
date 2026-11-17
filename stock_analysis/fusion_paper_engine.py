# -*- coding: utf-8 -*-
"""融合策略模拟交易引擎：只扫描已批准策略并生成模拟待执行委托。"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Callable

import pandas as pd

from . import bonds, fusion_live, store, strategy_fusion
from .log import get_logger

log = get_logger("fusion_paper_engine")


def scan_approved_signals_once(now: datetime | None = None) -> dict:
    """扫描已完成分钟Bar；按上一已完成交易日市场状态与审批版本生成幂等委托。"""
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    now_utc = now.astimezone(timezone.utc)
    now_local_naive = now.replace(tzinfo=None)
    fusion_live.ensure_schema()
    conn = store.connect()
    conn.execute(
        """UPDATE fusion_paper_order SET status='expired',updated_at=?
           WHERE status='pending' AND expires_at<?""",
        (now_utc.isoformat(), now_utc.isoformat()),
    )
    conn.commit()

    approvals = conn.execute(
        """SELECT strategy_id,strategy_version,regime,variant_key,risk_profile
           FROM fusion_live_approval WHERE approved=1
           ORDER BY strategy_id,strategy_version,regime"""
    ).fetchall()
    if not approvals:
        return {"scanned": 0, "signals": 0, "orders_created": 0,
                "orders_reused": 0, "skipped": 0, "reason": "没有已批准策略"}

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
    if spot is None or spot.empty or not {"code", "amount"}.issubset(spot.columns):
        return {"scanned": 0, "signals": 0, "orders_created": 0,
                "orders_reused": 0, "skipped": len(approvals),
                "market_regime": current_regime, "reason": "转债行情池缺失，fail-closed"}
    codes = (spot.assign(amount=pd.to_numeric(spot["amount"], errors="coerce"))
             .dropna(subset=["amount"]).sort_values("amount", ascending=False)
             ["code"].astype(str).head(30).tolist())

    stats = {"scanned": 0, "signals": 0, "orders_created": 0,
             "orders_reused": 0, "skipped": 0, "market_regime": current_regime}
    for strategy_id, version, approved_regime, variant_key, risk_profile in approvals:
        if approved_regime != current_regime:
            continue
        definition = store.get_fusion_strategy(strategy_id, int(version))
        if not definition:
            stats["skipped"] += len(codes)
            continue
        execution = definition.get("execution") or {}
        quantity = int(execution.get("paper_quantity", 10))
        if quantity < 10 or quantity % 10:
            log.warning("模拟扫描跳过非法委托数量 strategy=%s version=%s", strategy_id, version)
            stats["skipped"] += len(codes)
            continue
        for code in codes:
            stats["scanned"] += 1
            try:
                # 已有持仓或未过期委托时不再叠加同策略同券敞口。
                active = conn.execute(
                    """SELECT 1 FROM fusion_paper_position
                       WHERE strategy_id=? AND strategy_version=? AND code=? AND status='open'
                       UNION ALL
                       SELECT 1 FROM fusion_paper_order
                       WHERE strategy_id=? AND strategy_version=? AND code=? AND status='pending'
                       LIMIT 1""",
                    (strategy_id, int(version), code,
                     strategy_id, int(version), code),
                ).fetchone()
                if active:
                    continue
                bars = bonds.fetch_bond_kline(code, "1")
                if bars is None or len(bars) < 60:
                    stats["skipped"] += 1
                    continue
                stock_bars = None
                if "stock_linkage" in (definition.get("config") or {}).get("dimensions", {}):
                    try:
                        mapping = bonds.bond_stock_mapping(code)
                        stock_code = mapping.get("stock_code")
                        if stock_code:
                            from .bonds import fetch_stock_kline
                            stock_bars = fetch_stock_kline(stock_code, "1")
                    except Exception:
                        # 联动维度数据缺失时，build_fusion_signals 会按不可用处理；
                        # 不允许用其他代码/时间戳的数据代替。
                        stock_bars = None
                signals = strategy_fusion.build_fusion_signals(
                    bars, definition["config"], stock_bars=stock_bars)
                signal_bars = signals["bars"].reset_index(drop=True)
                stamps = pd.to_datetime(signal_bars["datetime"])
                # 保守假设数据源时间戳是Bar起始时刻，至少再经过完整1分钟才允许确认。
                completed = stamps + pd.Timedelta(minutes=1) <= pd.Timestamp(now_local_naive)
                completed_indices = signal_bars.index[completed].tolist()
                if not completed_indices:
                    stats["skipped"] += 1
                    continue
                idx = completed_indices[-1]
                if not bool(signals["entry"].iloc[idx]):
                    continue
                stats["signals"] += 1
                signal_at = pd.Timestamp(signal_bars.iloc[idx]["datetime"]).to_pydatetime()
                if signal_at.tzinfo is None:
                    signal_at = signal_at.astimezone()
                signal_at = signal_at.astimezone(timezone.utc)
                # 全链路时间统一存UTC，避免本地时区字符串比较造成委托错误过期。
                approval = fusion_live.select_approved_variant(
                    strategy_id, int(version), current_regime)
                if not approval or approval["variant_key"] != variant_key:
                    stats["skipped"] += 1
                    continue
                expires_at = signal_at + timedelta(minutes=3)
                result = fusion_live.enqueue_paper_order(
                    strategy_id, int(version), code, current_regime, variant_key,
                    signal_at.isoformat(), expires_at.isoformat(), quantity)
                if result.get("idempotent_reuse"):
                    stats["orders_reused"] += 1
                else:
                    stats["orders_created"] += 1
                    fusion_live.record_paper_event({
                        "event_type": "signal", "code": code,
                        "strategy_id": strategy_id, "strategy_version": int(version),
                        "occurred_at": signal_at.isoformat(),
                        "market_regime": current_regime,
                        "signal_score": float(signals["score"].iloc[idx]),
                        "price": float(signal_bars.iloc[idx]["close"]),
                        "quantity": quantity, "reason": "已完成分钟Bar确认且策略审批有效",
                        "decision": {"variant_key": variant_key, "risk_profile": risk_profile,
                                     "order_id": result["order_id"]},
                    })
            except Exception as exc:
                stats["skipped"] += 1
                log.warning("模拟策略扫描跳过 strategy=%s version=%s code=%s: %s",
                            strategy_id, version, code, exc)
    return stats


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
                if store.is_trading_time():
                    self.last_result = self._scan_fn()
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
                "interval_seconds": self.interval_seconds}


paper_engine = FusionPaperEngine()
